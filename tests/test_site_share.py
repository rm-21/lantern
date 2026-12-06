"""A note as one Markdown file to share (DESIGN.md §3.4)."""

import base64
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest
from helpers import note, project_file, write

from lantern.check import load_manifest
from lantern.site.model import Page, build_model
from lantern.site.share import note_markdown

ISLAND_CLASS = load_manifest().island_class
PNG = b"\x89PNG\r\n\x1a\nnot really"
BODY = """\
## Rates

See ![the curve](assets/curve.png) and [the other note](other.md), and ![elsewhere](https://example.com/x.png).

```lantern-chart
type: bar
title: Calls | per hour
file: assets/calls.csv
```

- a list
  ```lantern-chart
  type: line
  data: [[1, 2.5], [2, 3]]
  ```

<div class="lt-island" id="demo" data-title="Parts &amp; pieces">
  <p>Island text</p>
  <script type="module">lantern.island("demo");</script>
</div>

```mermaid
graph LR
  a --> b
```

Maths stays: \\(x^2\\).
"""


def page_in(tmp_path: Path, body: str) -> tuple[Page, Path]:
    root = write(
        tmp_path / "space",
        {
            "orbit/.lantern.json": project_file("Orbit"),
            "orbit/limits.md": note(body, title="Rate limits"),
            "orbit/assets/calls.csv": "hour,calls\n09:00,120\n10:00,\n",
            "orbit/assets/curve.png": PNG,
        },
    )
    model = build_model(root, {PurePosixPath("orbit/limits.md"): datetime(2026, 12, 1, tzinfo=UTC)})
    return model.projects[0].pages[0], root


def test_the_file_has_the_title_and_summary_then_the_note(tmp_path: Path) -> None:
    page, root = page_in(tmp_path, "Some text.\n")
    assert note_markdown(page, ISLAND_CLASS, root) == "# Rate limits\n\nWhat it is.\n\nSome text.\n"


def test_what_only_the_site_shows_is_turned_into_markdown_that_stands_alone(tmp_path: Path) -> None:
    page, root = page_in(tmp_path, BODY)
    text = note_markdown(page, ISLAND_CLASS, root)
    curve = base64.b64encode(PNG).decode()
    assert f"![the curve](data:image/png;base64,{curve})" in text
    assert "[the other note](other.md)" in text  # links stay as written
    assert "![elsewhere](https://example.com/x.png)" in text
    assert "**Calls | per hour**\n\n| x | calls |\n|---|---|\n| 09:00 | 120 |\n| 10:00 |  |\n" in text
    assert "- a list\n\n  **Chart**\n\n  | x | Values |\n  |---|---|\n  | 1 | 2.5 |\n  | 2 | 3 |\n" in text
    assert "*Interactive: Parts & pieces (open the note on its site to use it).*" in text
    assert "Island text" not in text
    assert "<script" not in text
    assert "```mermaid\ngraph LR\n  a --> b\n```" in text
    assert "Maths stays: \\(x^2\\)." in text
    assert "lantern-chart" not in text


def test_a_chart_that_cant_be_read_names_the_note_and_line(tmp_path: Path) -> None:
    page, root = page_in(tmp_path, "```lantern-chart\ntype: bar\nfile: assets/missing.csv\n```\n")
    with pytest.raises(ValueError, match=r"orbit/limits\.md, line 1: "):
        note_markdown(page, ISLAND_CLASS, root)


@pytest.mark.parametrize(
    "written",
    [
        "![gone](assets/missing.png)",  # not in the space
        "![text](assets/calls.csv)",  # not an image
        "![top](/assets/curve.png)",  # from the site's top, not the note
        "![here](#curve)",
        "![above](../../curve.png)",  # climbs out of the space
    ],
)
def test_an_image_that_isnt_one_in_the_space_is_left_as_written(tmp_path: Path, written: str) -> None:
    page, root = page_in(tmp_path, f"See {written}.\n")
    assert f"See {written}.\n" in note_markdown(page, ISLAND_CLASS, root)


@pytest.mark.parametrize(
    ("island", "line"),
    [
        (
            '<div class="lt-island" id="demo" data-title=\'Gears\'>',
            "*Interactive: Gears (open the note on its site to use it).*",
        ),
        ('<div class="lt-island" id="demo">', "*Interactive (open the note on its site to use it).*"),
    ],
)
def test_an_island_is_named_by_its_title_when_it_has_one(tmp_path: Path, island: str, line: str) -> None:
    page, root = page_in(tmp_path, f"{island}\n  <p>Text</p>\n</div>\n\nAfter.\n")
    assert note_markdown(page, ISLAND_CLASS, root).endswith(f"{line}\n\nAfter.\n")


def test_a_bar_in_a_value_is_escaped_in_its_cell(tmp_path: Path) -> None:
    page, root = page_in(tmp_path, '```lantern-chart\ntype: bar\ndata: [["a|b", 1]]\n```\n')
    assert "| a\\|b | 1 |" in note_markdown(page, ISLAND_CLASS, root)


@pytest.mark.parametrize(
    "opened", ["```lantern-chart\ntype: bar\n", '<div class="lt-island" id="demo">\n  <p>Text</p>\n']
)
def test_a_block_left_open_is_left_as_written(tmp_path: Path, opened: str) -> None:
    page, root = page_in(tmp_path, opened)
    assert note_markdown(page, ISLAND_CLASS, root).endswith(f"\n\n{opened}")


def test_markup_a_note_only_quotes_is_left_as_written(tmp_path: Path) -> None:
    quoted = (
        "~~~markdown\n"
        "```lantern-chart\ntype: bar\ndata: [[1, 2]]\n```\n\n"
        '<div class="lt-island" id="demo">\n  <p>Text</p>\n</div>\n\n'
        "![the curve](assets/curve.png)\n"
        "~~~\n\n"
        "In a sentence: `![the curve](assets/curve.png)`.\n"
    )
    page, root = page_in(tmp_path, quoted)
    assert note_markdown(page, ISLAND_CLASS, root) == f"# Rate limits\n\nWhat it is.\n\n{quoted}"


@pytest.mark.parametrize("data", [None, b"hour,calls\n\xff\xfe,1\n"], ids=["missing", "not UTF-8"])
def test_a_data_file_that_cant_be_read_names_the_note_and_line(tmp_path: Path, data: bytes | None) -> None:
    page, root = page_in(tmp_path, "Text.\n\n```lantern-chart\ntype: bar\nfile: assets/data.csv\n```\n")
    if data is not None:
        (root / "orbit/assets/data.csv").write_bytes(data)
    with pytest.raises(ValueError, match=r"orbit/limits\.md, line 3: .*assets/data\.csv"):
        note_markdown(page, ISLAND_CLASS, root)
