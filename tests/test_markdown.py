from lantern.check import load_manifest
from lantern.check.markdown import Document, plain_text
from lantern.check.markdown import scan as scan_with

ISLAND_CLASS = load_manifest().island_class


def scan(body: str, first_line: int) -> Document:
    return scan_with(body, first_line, island_class=ISLAND_CLASS)


def targets(document: Document) -> list[tuple[str, int, bool]]:
    return [(link.target, link.line, link.image) for link in document.links]


def test_links_images_and_line_numbers() -> None:
    body = 'Intro [a](a.md) and ![pic](assets/p.png "t").\n\nNext [b](<b c.md>) line.\n'
    assert targets(scan(body, 10)) == [("assets/p.png", 10, True), ("a.md", 10, False), ("b c.md", 12, False)]


def test_link_text_wrapping_across_lines_keeps_its_start_line() -> None:
    document = scan("A long [link whose text\nwraps](x.md) here.\n", 5)
    assert targets(document) == [("x.md", 5, False)]


def test_image_inside_link_is_both() -> None:
    assert targets(scan("[![alt](assets/a.png)](page.md)\n", 1)) == [
        ("assets/a.png", 1, True),
        ("page.md", 1, False),
    ]


def test_code_spans_maths_escapes_and_autolinks_hide_links_and_tags() -> None:
    body = "`[a](x.md) <b>` and $a<b$ and \\[c](y.md) and <https://example.com> and $$\n<i>\n$$\n"
    document = scan(body, 1)
    assert document.links == []
    assert document.tags == []


def test_fences_skip_their_content_even_in_quotes_and_lists() -> None:
    body = (
        "```python\n[a](x.md)\n```\n"
        "> ```\n> <div>\n> ```\n"
        "1. item\n\n   ~~~~text\n   <b>\n   ~~~~\n"
        "``` unclosed\n[b](y.md)\n"
    )
    document = scan(body, 1)
    assert [(fence.lang, fence.line, fence.closed) for fence in document.fences] == [
        ("python", 1, True),
        ("", 4, True),
        ("text", 9, True),
        ("unclosed", 12, False),
    ]
    assert document.links == []
    assert document.tags == []


def test_display_maths_block_is_skipped() -> None:
    assert scan("$$\na <b> c\n$$\n", 1).tags == []


def test_an_unclosed_maths_block_is_scanned_as_text() -> None:
    assert [tag.name for tag in scan("$$\na <b> c\n", 1).tags] == ["b"]


def test_a_lone_dollar_pair_closing_inline_maths_is_not_a_block() -> None:
    assert [tag.name for tag in scan("Inline $$x\n$$ then <b>\nmore.\n", 1).tags] == ["b"]


def test_headings_atx_and_setext() -> None:
    body = "# One\n\nTwo\n===\n\n## Three `code` [link](x.md) ##\n\nFour\n----\n\n- item\n---\n"
    headings = scan(body, 3).headings
    assert [(heading.level, heading.text, heading.line) for heading in headings] == [
        (1, "One", 3),
        (1, "Two", 5),
        (2, "Three code link", 8),
        (2, "Four", 10),
    ]


def test_callouts_and_reference_definitions() -> None:
    body = (
        "> [!note]\n> Text with [a](a.md).\n\n> [!danger] Loud\n\n[ref]: other.md#part\n\n"
        "> [!tip]- Folded\n\n> Prose first\n> [!note] isn't a callout\n"
    )
    document = scan(body, 1)
    assert [(callout.kind, callout.line) for callout in document.callouts] == [("note", 1), ("danger", 4), ("tip", 8)]
    assert targets(document) == [("a.md", 2, False), ("other.md#part", 6, False)]


def test_island_block_runs_to_its_matching_div_across_blank_lines() -> None:
    body = (
        "Before.\n\n"
        '<div class="lt-island" id="sim" data-title="Sim">\n'
        "  <div>inner</div>\n\n"
        '  <script type="module">\n    if (a < b && c) {}\n    const s = "</div>";\n  </script>\n'
        "</div>\n\n"
        "After [a](a.md).\n"
    )
    document = scan(body, 1)
    assert len(document.islands) == 1
    island = document.islands[0]
    assert (island.line, island.closed) == (3, True)
    assert island.html.endswith("</div>")
    assert document.tags == []
    assert targets(document) == [("a.md", 12, False)]


def test_a_plain_fence_isnt_closed_by_a_quoted_fence_line() -> None:
    document = scan("```text\n> ```\nstill code\n```\n", 1)
    assert [(fence.line, fence.content) for fence in document.fences] == [(1, ("> ```", "still code"))]


def test_island_class_comes_from_the_caller() -> None:
    body = '<div class="box lt-island" id="x" data-title="X">\n</div>\n'
    assert len(scan(body, 1).islands) == 1
    assert scan_with(body, 1, island_class="other").islands == []
    assert scan_with('<div class="lt-island-x">\n</div>\n', 1, island_class="lt-island").islands == []


def test_a_comment_over_several_lines_hides_its_blocks() -> None:
    body = "<!--\n# Old title\n```\n[a](a.md)\n-->\n\n[b](b.md) <!-- one line --> [c](c.md)\n"
    document = scan(body, 1)
    assert (document.headings, document.fences) == ([], [])
    assert targets(document) == [("b.md", 7, False), ("c.md", 7, False)]


def test_island_class_must_be_the_class_attribute() -> None:
    for start in ['<div data-class="lt-island" id="x">', '<div data-x=\'class="lt-island"\' id="x">']:
        assert scan(f"{start}\n</div>\n", 1).islands == []


def test_custom_elements_dont_count_as_divs() -> None:
    body = '<div class="lt-island" id="x" data-title="X">\n<div-x>\n</div>\n\nafter <b>x</b>\n'
    document = scan(body, 1)
    assert [(island.closed, island.html.count("\n")) for island in document.islands] == [(True, 2)]
    assert [tag.name for tag in document.tags] == ["b", "b"]


def test_unclosed_island() -> None:
    document = scan('<div class="lt-island" id="x" data-title="X">\n<p>hi</p>\n', 1)
    assert [island.closed for island in document.islands] == [False]


def test_tags_and_wiki_links_in_prose() -> None:
    document = scan('Text <span class="x">s</span> and <details open>, [[Wiki Page]]\n', 1)
    assert [(tag.name, tag.closing, tag.attributes) for tag in document.tags] == [
        ("span", False, (("class", "x"),)),
        ("span", True, ()),
        ("details", False, (("open", None),)),
    ]
    assert [link.target for link in document.wiki_links] == ["Wiki Page"]


def test_plain_text() -> None:
    assert plain_text("**Bold** _it_ `a*b` [link](x.md) ![img](i.png) <b>t</b> snake_case \\*") == (
        "Bold it a*b link t snake_case *"
    )


def test_pathological_lines_scan_in_linear_time() -> None:
    # Each of these took quadratic time with an unbounded pattern; 200,000 characters would hang.
    for unit in ["<div a ", '<div a="b" ', "[a](", "![", "[[", "a ` b ", "$a ", "<a ", "a.b.c.d@", "key=", '[a](x "']:
        scan(unit * (200_000 // len(unit)), 1)


def test_an_angle_bracket_link_target_isnt_a_tag() -> None:
    document = scan("Next [b](<b c.md>) and [<kbd>x</kbd>](k.md).\n", 1)
    assert targets(document) == [("b c.md", 1, False), ("k.md", 1, False)]
    assert [tag.name for tag in document.tags] == ["kbd", "kbd"]


def test_a_footnote_definition_isnt_a_link_definition() -> None:
    assert targets(scan("Text.[^1]\n\n[^1]: See the docs for more.\n", 1)) == []


def test_a_backslash_inside_a_code_span_isnt_an_escape() -> None:
    document = scan("Path `C:\\dir\\` then [a](bad.md) then `x`.\n", 1)
    assert targets(document) == [("bad.md", 1, False)]


def test_plain_text_reads_an_escaped_backtick_before_code_spans() -> None:
    assert plain_text("\\`a `b`") == "`a b"
