"""The renderer, against real Zensical: real builds of small spaces (DESIGN.md §13)."""

import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path, PurePosixPath

import pytest
from helpers import note, project_file, write

from lantern import space
from lantern.check import check, folder_tree, load_manifest
from lantern.service.app import API_PREFIX
from lantern.site import zensical
from lantern.site.model import build_model
from lantern.site.zensical import RenderError, _clean_search, _list_for_offline, _prepare_body, render

ISLAND_CLASS = load_manifest().island_class
DAY = datetime(2026, 12, 1, tzinfo=UTC)

NOTE_A = """\
---
id: A000000001
title: Merge <b>sort</b>
summary: How parts & pieces merge.
tags: [nse, fetching]
order: 1
---
Prose word plughword. See [the other](b.md#second-heading) and [moon](../moon/x.md).

> [!tip]
> A callout.

- [ ] To do
- [x] Done

```python
def zorblax(): pass
```

<details open>
<summary>More</summary>

Hidden **folded** text.

</details>

<div class="lt-island" id="merge-sim" data-title="Merge sim">
  <noscript>Fallback xyzzyword.</noscript>
  <script type="module">
    const el = lantern.island("merge-sim");
    if (1 < 2 && el) { el.dataset.x = "<b>"; }

    el.dataset.y = "after a blank line";
  </script>
</div>

## Rate limits: NSE & BSE

## Café — déjà vu

## Step 1. Fetch

## Step 1. Fetch
"""

NOTE_B = note(
    "## Second heading\n\nText.\n\n```mermaid\ngraph LR\n  a --> b\n```\n",
    note_id="B000000001",
    title="Other",
    extra="tags: [nse]\n",
)
MOON_INDEX = note("Welcome.\n", note_id="C000000001", title="Moon home")
GUIDE_INDEX = note("Guide home.\n", note_id="F000000001", title="Guide")
GUIDE_STEP = note("A step.\n", note_id="F000000002", title="Step")
LOOSE_END = note("The end.\n", note_id="F000000003", title="End")
MOON_X = note("Back to [a](../orbit/a.md), where $x^2$.\n", note_id="D000000001", title="X")
MOON_Y = note("```lantern-chart\ntype: bar\ntitle: Y\nfile: assets/y.csv\n```\n", note_id="D000000002", title="Y")

NOTE_PATH = PurePosixPath("orbit/n.md")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = write(
        tmp_path_factory.mktemp("space"),
        {
            "orbit/.lantern.json": project_file("Orbit <i>"),
            "orbit/a.md": NOTE_A,
            "orbit/b.md": NOTE_B,
            "orbit/assets/d.csv": "a,b\n1,2\n",
            "orbit/guide/index.md": GUIDE_INDEX,
            "orbit/guide/step.md": GUIDE_STEP,
            "orbit/loose/end.md": LOOSE_END,
            "moon/.lantern.json": project_file("Moon"),
            "moon/index.md": MOON_INDEX,
            "moon/x.md": MOON_X,
            "moon/y.md": MOON_Y,
            "moon/assets/y.csv": "a,b\n1,2\n",
        },
    )
    tree = folder_tree(root)
    assert check(tree, tree.paths(), load_manifest()) == []  # the renderer only ever sees checked trees
    updated = {path: DAY for path in tree.paths() if path.suffix == space.NOTE_SUFFIX}
    return render(build_model(root, updated), tmp_path_factory.mktemp("out") / "build", island_class=ISLAND_CLASS)


def html(site: Path, url: str) -> str:
    return (site / url.strip("/") / "index.html").read_text(encoding="utf-8")


def test_note_pages_follow_the_page_contract(site: Path) -> None:
    page = html(site, "/orbit/a/")
    assert '<div data-lantern-note="orbit/A000000001" data-lantern-page="orbit/a">' in page
    assert "<h1>Merge &lt;b&gt;sort&lt;/b&gt;</h1>" in page
    assert '<p class="lt-summary">How parts &amp; pieces merge.</p>' in page
    assert '<time class="lt-date" datetime="2026-12-01T00:00:00+00:00">2026-12-01</time>' in page
    assert not any("data-lantern-note" in html(site, url) for url in ("/", "/orbit/", "/tags/"))


def test_titles_are_text_everywhere_zensical_puts_them(site: Path) -> None:
    page = html(site, "/orbit/a/")
    assert "<b>sort" not in page
    assert "Orbit <i>" not in page
    assert "<title>Merge &lt;b&gt;sort&lt;/b&gt; - Lantern</title>" in page
    items = json.loads((site / "search.json").read_text(encoding="utf-8"))["items"]
    assert all("<b>" not in item["title"] and "<i>" not in " ".join(item["path"]) for item in items)


def test_neutral_syntax_renders(site: Path) -> None:
    page = html(site, "/orbit/a/")
    assert '<div class="admonition tip">' in page
    assert '<a href="../b/#second-heading">the other</a>' in page
    assert '<a href="../../moon/x/">moon</a>' in page
    assert "Hidden <strong>folded</strong> text." in page
    assert page.count('<ul class="task-list">') == 1
    assert '<input type="checkbox" disabled/><span class="task-list-indicator">' in page
    assert '<input type="checkbox" disabled checked/><span class="task-list-indicator">' in page
    assert '<a href="../../orbit/a/">a</a>' in html(site, "/moon/x/")


def test_islands_pass_through_unchanged(site: Path) -> None:
    page = html(site, "/orbit/a/")
    start = NOTE_A.index('<div class="lt-island"')
    island = NOTE_A[start : NOTE_A.index("</div>", start) + len("</div>")]
    assert island in page


def test_heading_anchors_are_the_ones_space_predicts(site: Path) -> None:
    found = re.findall(r'<h2 id="([^"]+)"', html(site, "/orbit/a/"))
    texts = ["Rate limits: NSE & BSE", "Café — déjà vu", "Step 1. Fetch", "Step 1. Fetch"]
    assert found == space.heading_anchors(texts)


def test_search_covers_prose_and_tags_but_not_code_or_islands(site: Path) -> None:
    items = json.loads((site / "search.json").read_text(encoding="utf-8"))["items"]
    text = " ".join(item["text"] for item in items)
    assert "plughword" in text
    assert "How parts &amp; pieces merge." in text
    assert "zorblax" not in text
    assert "xyzzyword" not in text
    assert next(item for item in items if item["location"] == "orbit/a/")["tags"] == ["nse", "fetching"]
    assert {"", "tags/"}.isdisjoint(item["location"] for item in items)  # the home and tags pages
    assert "orbit/" in {item["location"] for item in items}


def test_pages_lantern_makes(site: Path) -> None:
    home = html(site, "/")
    stamp = '<time class="lt-date" datetime="2026-12-01T00:00:00+00:00">2026-12-01</time>'
    meta = f'<span class="lt-meta">5 pages, last update {stamp}</span>'
    about = '<span class="lt-about">Orbit &lt;i&gt; notes.</span>'
    assert (
        f'<li data-pages="5" data-updated="2026-12-01T00:00:00+00:00"><a href="orbit/">Orbit &lt;i&gt;</a>{about}{meta}'
        in home
    )
    assert f'<li>{stamp}<a href="moon/x/">X</a><span class="lt-in">Moon</span></li>' in home
    assert "<title>Lantern</title>" in home
    assert len(re.findall(r'<h2 id="[a-z-]+" class="lt-label">', home)) == 2  # the rows' labels, which site.css styles
    assert '<a href="moon/">Moon</a>' in home
    assert '<a href="orbit/a/">Merge &lt;b&gt;sort&lt;/b&gt;</a>' in home
    orbit = html(site, "/orbit/")
    assert '<a href="a/">Merge &lt;b&gt;sort&lt;/b&gt;</a>' in orbit
    assert '<li><a href="guide/">Guide</a>\n<ul>\n<li><a href="guide/step/">Step</a></li>' in orbit
    assert '<li>loose\n<ul>\n<li><a href="loose/end/">End</a></li>' in orbit
    assert "Welcome." in html(site, "/moon/")
    tags = html(site, "/tags/")
    assert '<h2 id="nse">nse</h2>' in tags
    assert '<a href="../orbit/b/">Other</a>' in tags
    assert '<a href="../../tags/#nse" class="md-tag">nse</a>' in html(site, "/orbit/a/")


def test_assets_are_copied(site: Path) -> None:
    assert (site / "orbit/assets/d.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"


def test_no_tag_loads_anything_from_another_site(site: Path) -> None:
    # Script text isn't searched: the theme's Mermaid loader is an open item (DESIGN.md §14).
    for page in site.rglob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"<(?:script|link|img)[^>]+(?:src|href)=\"(?:https?:)?//", text), page


def test_small_projects_and_a_space_without_tags(tmp_path: Path) -> None:
    files = {"one/.lantern.json": project_file("One"), "one/n.md": note(), "none/.lantern.json": project_file("None")}
    site = render(
        build_model(write(tmp_path / "space", files), {PurePosixPath("one/n.md"): DAY}),
        tmp_path / "b",
        island_class=ISLAND_CLASS,
    )
    home = html(site, "/")
    assert (
        '<li data-pages="0"><a href="none/">None</a>'
        '<span class="lt-about">None notes.</span><span class="lt-meta">0 pages</span>' in home
    )
    assert 'One notes.</span><span class="lt-meta">1 page, last update' in home
    assert "No page has tags yet." in html(site, "/tags/")


def test_empty_space_renders_a_home_page(tmp_path: Path) -> None:
    root = write(tmp_path / "space", {".lantern/meta.yaml": "format: 1\n"})
    site = render(build_model(root, {}), tmp_path / "build", island_class=ISLAND_CLASS)
    assert "Nothing is published yet" in html(site, "/")


def test_only_real_details_and_island_openers_are_marked() -> None:
    body = (
        "`<details>` in code\n\n<details>\n<summary>S</summary>\n\nx\n\n</details>\n\n"
        '```html\n<details>\n<div class="lt-island">\n```\n\n'
        '<div class="lt-island" id="i" data-title="I">\n<div>inner</div>\n</div>\n'
    )
    marked = _prepare_body(body, ISLAND_CLASS, NOTE_PATH, Path()).splitlines()
    assert marked[0] == "`<details>` in code"
    assert marked[2] == "<details markdown>"
    assert marked[10:12] == ["<details>", '<div class="lt-island">']
    assert marked[14:16] == ['<div data-search-exclude class="lt-island" id="i" data-title="I">', "<div>inner</div>"]


def test_unclosed_details_and_islands_are_still_marked() -> None:
    # The checker refuses both; marking them anyway keeps the renderer from depending on it.
    body = '<details>\n<summary>S</summary>\n\n<div class="lt-island" id="i" data-title="I">\n<p>x</p>\n'
    assert _prepare_body(body, ISLAND_CLASS, NOTE_PATH, Path()).splitlines()[0::3] == [
        "<details markdown>",
        '<div data-search-exclude class="lt-island" id="i" data-title="I">',
    ]


def test_search_loses_code_blocks_only(tmp_path: Path) -> None:
    index = tmp_path / "search.json"
    texts = [
        "<p>the &lt;pre&gt; tag</p><pre><code>x = 1</code></pre><p>after</p>",
        "<pretty>kept</pretty> <pre-x>kept too</pre-x> <PRE class=a>gone\nline</PRE> end",
        "<pre>never closed, kept",
    ]
    index.write_text(json.dumps({"items": [{"text": text} for text in texts]}), encoding="utf-8")
    _clean_search(index)
    assert [item["text"] for item in json.loads(index.read_text(encoding="utf-8"))["items"]] == [
        "<p>the &lt;pre&gt; tag</p> <p>after</p>",
        "<pretty>kept</pretty> <pre-x>kept too</pre-x>   end",
        "<pre>never closed, kept",
    ]


def test_search_holds_maths_as_plain_text_and_inline_code_as_written(tmp_path: Path) -> None:
    index = tmp_path / "search.json"
    texts = [
        "<p>try \\(n\\) waits \\(\\min(c, 2^n)\\) s</p>",
        "<p>at most</p> \\[ b +\\, r t \\] <p>about \\(1.25 \\times 10^{8}\\)</p>",
        "<p>write <code>\\(b\\)</code> for \\(b\\), or \\(x never closed</p>",
    ]
    index.write_text(json.dumps({"items": [{"text": text} for text in texts]}), encoding="utf-8")
    _clean_search(index)
    assert [item["text"] for item in json.loads(index.read_text(encoding="utf-8"))["items"]] == [
        "<p>try n waits min(c, 2^n) s</p>",
        "<p>at most</p> b + r t <p>about 1.25 times 10^8</p>",
        "<p>write <code>\\(b\\)</code> for b, or \\(x never closed</p>",
    ]


def test_every_details_on_a_line_is_marked_once() -> None:
    assert _prepare_body(
        "<details><summary>a</summary></details> <DETAILS open>\n", ISLAND_CLASS, NOTE_PATH, Path()
    ) == ("<details markdown><summary>a</summary></details> <details markdown open>\n")


def test_unusual_titles_make_valid_config(tmp_path: Path) -> None:
    title = 'Quote " back \\ tab\t and 🚀'
    root = write(
        tmp_path / "space", {"orbit/.lantern.json": project_file("Orbit"), "orbit/n.md": note(title=f"'{title}'")}
    )
    site = render(build_model(root, {PurePosixPath("orbit/n.md"): DAY}), tmp_path / "build", island_class=ISLAND_CLASS)
    assert "<h1>Quote &quot; back \\ tab\t and 🚀</h1>" in html(site, "/orbit/n/")


def test_a_failing_build_raises_with_zensicals_output(tmp_path: Path) -> None:
    files = {"orbit/.lantern.json": project_file("Orbit"), "orbit/n.md": note("See [gone](gone.md).\n")}
    root = write(tmp_path / "space", files)
    with pytest.raises(RenderError, match=r"(?s)zensical build failed:.*gone\.md") as raised:
        render(build_model(root, {PurePosixPath("orbit/n.md"): DAY}), tmp_path / "build", island_class=ISLAND_CLASS)
    message = str(raised.value)
    assert "page does not exist" in message
    assert message.endswith("RuntimeError: Aborted because --strict flag is set\n")
    assert "\x1b" not in message
    assert "Traceback" not in message


def test_a_build_that_runs_too_long_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*args: object, **kwargs: object) -> None:
        assert kwargs["timeout"] == 7
        raise subprocess.TimeoutExpired("zensical", 7)

    monkeypatch.setattr(zensical.subprocess, "run", hang)
    root = write(tmp_path / "space", {})
    with pytest.raises(RenderError, match=r"zensical build took over 7 s and was stopped"):
        render(build_model(root, {}), tmp_path / "build", island_class=ISLAND_CLASS, timeout=7)


def test_a_chart_block_becomes_its_figure_with_its_data_file_inlined(tmp_path: Path) -> None:
    write(tmp_path, {"orbit/assets/d.csv": "hour,calls\n</script>,3\n"})
    body = "Before.\n\n  ```lantern-chart\n  type: bar\n  title: A <b>\n  file: assets/d.csv\n  ```\n\nAfter.\n"
    lines = _prepare_body(body, ISLAND_CLASS, NOTE_PATH, tmp_path).splitlines()
    assert (lines[0], lines[-1]) == ("Before.", "After.")
    figure = lines[2]
    assert figure.startswith('  <figure class="lt-chart" data-search-exclude><figcaption>A &lt;b&gt;</figcaption>')
    data = re.search(r'<script type="application/json">(.*?)</script>', figure)
    assert data is not None
    assert "<" not in data[1]  # nothing in the data can end its script element
    assert json.loads(data[1])["x"] == ["</script>"]
    assert "<th>&lt;/script&gt;</th><td>3</td>" in figure
    assert len(lines) == 5


@pytest.mark.parametrize(
    ("block", "problem"),
    [
        ("type: line\ndata: [[1]]", "data: a row has fewer than two values: give"),
        ("- 1", "the block must be a mapping of fields"),
        ("type: line\nfile: ../../x.csv", "../../x.csv is outside the space"),
        ("type: line\nfile: assets/missing.csv", "assets/missing.csv can't be read as text"),
        ("type: line\nfile: assets/latin.csv", "assets/latin.csv can't be read as text"),
    ],
)
def test_a_bad_chart_fails_the_render_naming_the_note(tmp_path: Path, block: str, problem: str) -> None:
    (tmp_path / "orbit" / "assets").mkdir(parents=True)
    (tmp_path / "orbit" / "assets" / "latin.csv").write_bytes("x,y\ncafé,1\n".encode("latin-1"))
    body = f"```lantern-chart\n{block}\n```\n"
    with pytest.raises(ValueError, match=rf"^orbit/n\.md, line 1: {re.escape(problem)}"):
        _prepare_body(body, ISLAND_CLASS, NOTE_PATH, tmp_path)


def test_an_unclosed_chart_block_is_left_as_written() -> None:
    body = "```lantern-chart\ntype: line\ndata: [[1]]\n"
    assert _prepare_body(body, ISLAND_CLASS, NOTE_PATH, Path()) == body


def test_the_site_carries_the_kit(site: Path) -> None:
    kit = site / "lantern" / "kit"
    assert {path.name for path in kit.iterdir()} == {
        "favicon.svg",
        "home.js",
        "lantern.css",
        "lantern.js",
        "mermaid-look.js",
        "share.js",
        "site.css",
        "threads.js",
        "vendor",
        "writing.js",
    }
    assert (kit / "vendor" / "mermaid" / "mermaid.min.js").is_file()
    assert 'type="module" src="../../lantern/kit/lantern.js"' in html(site, "/orbit/a/")
    assert not (site / "lantern" / "gallery").exists()  # the gallery is the kit's test, not a page


def test_the_site_lists_every_file_by_its_url_for_the_offline_copy(site: Path) -> None:
    assert (site / "offline.js").read_bytes() == (resources.files("lantern") / "kit" / "offline.js").read_bytes()
    listed = json.loads((site / "offline.json").read_text(encoding="utf-8"))
    files = {path.relative_to(site).as_posix() for path in site.rglob("*") if path.is_file()} - zensical.UNLISTED
    assert {path.name for path in site.iterdir()} >= zensical.UNLISTED
    urls = {url + "index.html" if url == "" or url.endswith("/") else url for url in listed["files"]}
    assert urls == files
    assert {"", "orbit/a/", "lantern/kit/lantern.js", "search.json", "404.html"} <= listed["files"].keys()
    assert listed["files"]["orbit/a/"] == hashlib.sha256((site / "orbit/a/index.html").read_bytes()).hexdigest()[:32]
    assert re.fullmatch(r"[0-9a-f]{32}", listed["version"])


def test_the_offline_lists_version_changes_with_any_file_and_only_then(tmp_path: Path) -> None:
    site = tmp_path / "site"
    write(site, {"index.html": "home", "a/index.html": "a", "x.css": "x"})
    _list_for_offline(site)
    first = json.loads((site / "offline.json").read_text(encoding="utf-8"))
    _list_for_offline(site)
    assert json.loads((site / "offline.json").read_text(encoding="utf-8")) == first
    (site / "x.css").write_text("y", encoding="utf-8")
    _list_for_offline(site)
    second = json.loads((site / "offline.json").read_text(encoding="utf-8"))
    assert second["version"] != first["version"]
    assert {url for url in first["files"] if first["files"][url] != second["files"][url]} == {"x.css"}


def test_the_offline_list_percent_encodes_each_url(tmp_path: Path) -> None:
    site = tmp_path / "site"
    write(site, {"index.html": "home", "a b/index.html": "a", "x#1?.png": "x", "é.png": "e", "(a)&b.png": "y"})
    _list_for_offline(site)
    listed = json.loads((site / "offline.json").read_text(encoding="utf-8"))
    assert set(listed["files"]) == {"", "a%20b/", "x%231%3F.png", "%C3%A9.png", "(a)&b.png"}


def test_the_offline_names_the_scripts_use_are_the_renderers_and_the_services() -> None:
    kit = resources.files("lantern") / "kit"
    worker = (kit / "offline.js").read_text(encoding="utf-8")
    assert f'const LIST = "{zensical.OFFLINE_LIST}";' in worker
    assert f'const API = new URL("{API_PREFIX.lstrip("/")}", ROOT).href;' in worker
    page = (kit / "lantern.js").read_text(encoding="utf-8")
    assert f'new URL("../../{zensical.OFFLINE_WORKER}", import.meta.url)' in page
    assert f'new URL("../../{zensical.OFFLINE_LIST}", import.meta.url)' in page  # asked to learn the site answers again


def test_each_note_page_offers_its_markdown_to_share(site: Path) -> None:
    shared = (site / "orbit/a/note.md").read_text(encoding="utf-8")
    assert shared.startswith("# Merge <b>sort</b>\n\nHow parts & pieces merge.\n\n")
    assert '<a class="lt-button lt-share" href="note.md" download="a.md" type="text/markdown">Share</a>' in html(
        site, "/orbit/a/"
    )
    assert 'download="guide.md"' in html(site, "/orbit/guide/")  # an index note is named by its folder
    assert (site / "orbit/guide/note.md").is_file()
    assert not (site / "note.md").exists()
    assert "lt-share" not in html(site, "/orbit/")  # a page Lantern makes isn't a note


def test_every_page_wears_lanterns_look(site: Path) -> None:
    page = html(site, "/orbit/a/")
    assert '<link rel="icon" href="../../lantern/kit/favicon.svg">' in page
    assert '<link rel="icon" href="./lantern/kit/favicon.svg">' in html(site, "/")
    assert "<title>Lantern</title>" in html(site, "/")  # not "Home - Lantern"
    assert "<title>Tags - Lantern</title>" in html(site, "/tags/")
    assert 'class="lt-logo"' in page
    assert 'href="../../lantern/kit/site.css"' in page
    for font in ("schibsted-grotesk", "geist-mono"):  # the two every page uses, preloaded
        for url, up in (("/orbit/a/", "../.."), ("/tags/", "..")):
            preload = f'<link rel="preload" href="{up}/lantern/kit/vendor/{font}/{font}-latin-wght-normal.woff2"'
            assert preload in html(site, url), (font, url)
    rail = page[page.index('class="md-nav md-nav--primary"') : page.index("md-sidebar--secondary")]
    links = re.findall(
        r'<a href="([^"]*)" class="md-nav__link[^"]*">\s*<span class="md-ellipsis">\s*([^<]*?)\s*</span>', rail
    )
    assert links == [
        ("../..", "Home"),
        ("../../moon/", "Moon"),  # another project, closed
        ("../", "Orbit &lt;i&gt;"),  # the current project, open on its pages
        ("././", "Merge &lt;b&gt;sort&lt;/b&gt;"),
        ("../guide/", "Guide"),
        ("../loose/end/", "loose"),
        ("../b/", "Other"),
        ("../../tags/", "Tags"),
    ]
    assert "md-tabs" not in page
    assert "md-header__title" not in page  # the logo stands for the site's name
    assert "md-footer" not in page
    assert "Made with" not in page
    assert "md-header__source" not in page


def test_rough_js_and_the_hand_font_load_only_where_something_is_drawn_by_hand(site: Path) -> None:
    rough, hand = "vendor/roughjs/rough.js", "shantell-sans-latin-wght-normal.woff2"
    assert rough in html(site, "/orbit/a/")  # an island
    assert rough not in html(site, "/tags/")
    assert hand in html(site, "/orbit/a/")
    assert hand not in html(site, "/tags/")
    for drawn in ("/orbit/b/", "/moon/x/"):  # only a diagram, only maths
        assert hand in html(site, drawn), drawn
        assert rough not in html(site, drawn), drawn
    assert hand in html(site, "/moon/y/")  # only a chart
    assert rough in html(site, "/moon/y/")
    diagram = html(site, "/orbit/b/")
    assert diagram.index("mermaid.min.js") < diagram.index("mermaid-look.js")
