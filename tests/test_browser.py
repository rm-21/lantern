"""The kit and the thread panel in a real browser, served with the service's own headers (DESIGN.md §13).

The site is built once with the real checker and Zensical, and served by ``make_server`` over a
fake forge. Playwright drives Chromium; axe checks accessibility.
"""

import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest
from axe_playwright_python.sync_playwright import Axe
from helpers import NOTE_ID, Clock, FakeForge, clone_at, free_port, note, project_file, serve_app, write
from playwright.sync_api import Browser, ConsoleMessage, Page, Playwright, Request, Route, sync_playwright

from lantern.check import check, errors, folder_tree, load_manifest
from lantern.forge.base import READER, Closure, Message, Thread, ThreadMeta
from lantern.service import build_loop, threads
from lantern.service.headers import CONTENT_SECURITY_POLICY
from lantern.site.model import build_model, write_note_index
from lantern.site.zensical import render

NOTE_KEY = f"orbit/{NOTE_ID}"
NOTE_URL = "/orbit/limits/"
UPDATED = datetime(2026, 12, 4, 23, 30, tzinfo=UTC)
"""The note's date: already the next day east of UTC."""
REPEATED = "the service counts its calls"
NOTE_BODY = f"""\
## Why limits exist

GitHub allows [a fixed number of calls](#backing-off) an hour, so {REPEATED} as it goes.

## Backing off

When the limit is reached it waits; then {REPEATED} again from zero.

<div class="lt-island" id="demo" data-title="A demo island">
  <p>Island text that no thread quotes</p>
</div>

```lantern-chart
type: bar
title: Calls per hour
file: assets/calls.csv
```
"""


@pytest.fixture(scope="module")
def data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A data folder whose ``current`` build is a real site: one note, and the gallery."""
    top = tmp_path_factory.mktemp("browser")
    space = write(
        top / "space",
        {
            "orbit/.lantern.json": project_file("Orbit"),
            "orbit/limits.md": note(NOTE_BODY, title="Rate limits"),
            "orbit/assets/calls.csv": "hour,calls\n09:00,120\n10:00,180\n11:00,90\n",
        },
    )
    tree = folder_tree(space)
    assert errors(check(tree, tree.paths(), load_manifest())) == []
    model = build_model(space, {PurePosixPath("orbit/limits.md"): UPDATED})
    folder = top / "data" / build_loop.BUILDS_DIR / "b1"
    render(model, folder / build_loop.RENDER_DIR, island_class=load_manifest().island_class)
    write_note_index(model, folder / build_loop.NOTE_INDEX)
    (folder / build_loop.BUILD_FILE).write_text(json.dumps({"commit": "c" * 40, "built_at": UPDATED.isoformat()}))
    (top / "data" / build_loop.CURRENT).symlink_to(Path(build_loop.BUILDS_DIR, "b1"), target_is_directory=True)
    return top / "data"


@dataclass
class Site:
    base: str
    forge: FakeForge
    clock: Clock


def serving(data: Path, *, with_threads: bool) -> Iterator[Site]:
    clock = Clock()
    builder = build_loop.Builder(data, clone_at(data / build_loop.REPO_DIR, "unused"), load_manifest(), clock=clock)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    for _, forge in serve_app(builder, clock, with_threads=with_threads, origin=base, port=port):
        yield Site(base, forge, clock)


@pytest.fixture
def site(data: Path) -> Iterator[Site]:
    """The site with threads over a fake forge, empty for each test."""
    yield from serving(data, with_threads=True)


@pytest.fixture(scope="module")
def playwright() -> Iterator[Playwright]:
    with sync_playwright() as driver:
        yield driver


@pytest.fixture(scope="module")
def browser(playwright: Playwright) -> Iterator[Browser]:
    browser = playwright.chromium.launch()
    yield browser
    browser.close()


@dataclass
class Watched:
    """What a page did that it shouldn't: requests to other sites, errors, and CSP refusals."""

    elsewhere: list[str]
    problems: list[str]


_OPENED: list[Watched] = []
"""What every page opened in the running test watched."""


@pytest.fixture(autouse=True)
def no_page_asks_another_site() -> Iterator[None]:
    """Fail any test whose pages asked another site for anything (DESIGN.md §13)."""
    _OPENED.clear()
    yield
    assert [url for watched in _OPENED for url in watched.elsewhere] == []


def watched_page(browser: Browser, origin: str, **context: object) -> tuple[Page, Watched]:
    """A new page, in a context of its own, whose requests outside ``origin`` and errors are watched."""
    page = browser.new_context(**context).new_page()  # ty: ignore[invalid-argument-type] - Playwright's own options
    watched = Watched([], [])
    _OPENED.append(watched)

    def on_request(request: Request) -> None:
        if not request.url.startswith((origin, "data:")):
            watched.elsewhere.append(request.url)

    def on_console(message: ConsoleMessage) -> None:
        if message.type == "error":
            watched.problems.append(message.text)

    page.on("request", on_request)
    page.on("console", on_console)
    page.on("pageerror", lambda error: watched.problems.append(str(error)))
    return page, watched


def open_page(browser: Browser, url: str, **context: object) -> tuple[Page, Watched]:
    """A watched page (see watched_page) at ``url``."""
    origin = re.match(r"https?://[^/]+", url)
    assert origin is not None
    page, watched = watched_page(browser, origin.group(0), **context)
    page.goto(url)
    return page, watched


def vendored(page: Page) -> list[str]:
    """The vendored files a page loads, scripts and style sheets, by their path under ``vendor/``."""
    urls = page.evaluate(
        "[...document.scripts].map(s => s.src).concat([...document.querySelectorAll('link[rel=stylesheet]')]"
        ".map(l => l.href))"
    )
    return sorted(url.split("/vendor/", 1)[1] for url in urls if "/vendor/" in url)


def until(condition: Callable[[], object], seconds: float = 5) -> None:
    """Wait for a condition checked from here: the CSP refuses the eval behind Playwright's wait_for_function."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.05)


def stored(site: Site, quote: str, *, prefix: str = "", suffix: str = "", heading: str = "", body: str = "Why?") -> int:
    """Put a thread straight into the fake forge, as if started earlier; its number."""
    meta = ThreadMeta(NOTE_KEY, "orbit/limits", "c" * 40, heading, quote, prefix, suffix)
    number = len(site.forge.stored) + 1
    site.forge.stored[number] = Thread(number, meta, (Message(READER, body, site.clock()),))
    return number


def select(page: Page, text: str, occurrence: int = 0, *, through: str | None = None) -> None:
    """Select ``text`` in the note (its ``occurrence``-th time), or from it to the end of ``through``."""
    page.evaluate(
        """([text, occurrence, through]) => {
          const root = document.querySelector("[data-lantern-note]");
          const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
          const found = [];
          for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            for (let at = node.data.indexOf(text); at >= 0; at = node.data.indexOf(text, at + 1)) {
              found.push([node, at]);
            }
          }
          const [node, at] = found[occurrence];
          const range = document.createRange();
          range.setStart(node, at);
          if (through === null) range.setEnd(node, at + text.length);
          else {
            const endWalker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
            for (let end = endWalker.nextNode(); end; end = endWalker.nextNode()) {
              const index = end.data.indexOf(through);
              if (index >= 0) { range.setEnd(end, index + through.length); break; }
            }
          }
          const selection = window.getSelection();
          selection.removeAllRanges();
          selection.addRange(range);
        }""",
        [text, occurrence, through],
    )


def start_thread(page: Page, question: str) -> None:
    page.get_by_role("button", name="Discuss", exact=True).click()
    page.get_by_label("Your question").fill(question)
    page.get_by_role("button", name="Send").click()


# ── the gallery ──────────────────────────────────────────────────────────────


def test_the_gallery_draws_charts_diagrams_maths_and_islands_from_the_site_alone(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}/lantern/gallery/")
    page.wait_for_selector("div.mermaid")
    assert page.locator("pre.mermaid").count() == 0
    assert page.locator(".lt-chart-box canvas").count() == 4
    assert page.evaluate("[...document.querySelectorAll('.lt-chart-box canvas')].every(c => Chart.getChart(c))")
    assert page.locator(".katex").count() >= 2
    assert page.locator(".katex-display").count() == 1
    island = page.get_by_role("group", name="Parts merging pairwise")
    island.get_by_role("slider").fill("16")
    assert island.locator("output").inner_text() == "16"
    drawn = (
        "(() => { const c = document.querySelector('#gallery-merge canvas'); return c.width > 0 && c.toDataURL() })()"
    )
    before = page.evaluate(drawn)
    island.get_by_role("slider").fill("3")
    until(lambda: page.evaluate(drawn) != before)
    assert watched.problems == []


def test_each_chart_type_is_drawn_from_its_data(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}/lantern/gallery/")
    page.locator(".lt-chart-box canvas").first.wait_for()
    drawn = page.evaluate(
        """[...document.querySelectorAll('.lt-chart-box canvas')].map(canvas => {
          const { config, options } = Chart.getChart(canvas);
          const first = config.data.datasets[0];
          return [config.type, first.data, first.fill, options.plugins.legend.display, options.scales.x.type,
                  options.scales.y.title.text, canvas.getAttribute('aria-label')];
        })"""
    )
    assert drawn == [
        ["line", [120, 150, 135, 170, 160], False, True, "category", "Requests", "Requests per day"],
        ["bar", [12, 8, 5], False, False, "category", "Notes", "Notes per project"],
        ["line", [40, 55, None, 70, 76], "origin", False, "category", "Hits", "Cache hits"],
        [
            "scatter",
            [{"x": 100, "y": 0.4}, {"x": 250, "y": 0.9}, {"x": 400, "y": 1.3}, {"x": 600, "y": 2.4}],
            False,
            False,
            "linear",
            "Seconds",
            "Size against build time",
        ],
    ]


def test_a_chart_fills_the_width_of_the_text(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}/lantern/gallery/")
    page.locator(".lt-chart-box canvas").first.wait_for()
    widths = page.evaluate(
        """[...document.querySelectorAll('figure.lt-chart')].map(figure =>
          [figure.getBoundingClientRect().width, figure.parentElement.getBoundingClientRect().width])"""
    )
    assert widths
    assert all(figure == column for figure, column in widths)  # the theme's figures shrink to fit


def test_charts_and_drawings_follow_a_switch_between_light_and_dark(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}/lantern/gallery/")
    page.locator(".lt-chart-box canvas").first.wait_for()
    line = "Chart.getChart(document.querySelector('.lt-chart-box canvas')).data.datasets[0].borderColor"
    series = "getComputedStyle(document.body).getPropertyValue('--lt-series-1').trim()"
    drawing = "document.querySelector('#gallery-merge canvas').toDataURL()"
    light, before = page.evaluate(line), page.evaluate(drawing)
    assert light == page.evaluate(series)
    page.evaluate("document.body.setAttribute('data-md-color-scheme', 'slate')")
    until(lambda: page.evaluate(line) == page.evaluate(series) != light)
    until(lambda: page.evaluate(drawing) != before)
    assert watched.problems == []


def test_the_island_api_names_what_it_cant_find_and_gives_drawings_a_name(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}/lantern/gallery/")
    page.get_by_role("group", name="Parts merging pairwise").wait_for()
    refused = "id => { try { lantern.island(id); return null } catch (error) { return error.message } }"
    assert page.evaluate(refused, "typo") == 'lantern.island: no island has the id "typo"'
    page.evaluate("document.body.append(Object.assign(document.createElement('div'), { id: 'plain' }))")
    assert page.evaluate(refused, "plain") == 'lantern.island: no island has the id "plain"'
    canvas = page.locator("#gallery-merge canvas")
    assert (canvas.get_attribute("role"), canvas.get_attribute("aria-label")) == ("img", "Parts merging pairwise")


def test_a_page_without_diagrams_maths_or_charts_loads_none_of_their_libraries(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}/")
    assert vendored(page) == []
    assert any(src.endswith("lantern/kit/lantern.js") for src in page.evaluate("[...document.scripts].map(s => s.src)"))


def test_a_page_with_only_a_chart_loads_only_chart_js(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    assert vendored(page) == ["chart.js/chart.umd.min.js"]


def test_pages_are_served_with_the_services_policy(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    response = page.goto(f"{site.base}/lantern/gallery/")
    assert response is not None
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


def test_dates_show_in_the_readers_time_zone(site: Site, browser: Browser) -> None:
    east, _ = open_page(browser, f"{site.base}{NOTE_URL}", timezone_id="Asia/Kolkata")
    assert east.locator(".lt-updated time").inner_text() == "2026-12-05"
    west, _ = open_page(browser, f"{site.base}{NOTE_URL}", timezone_id="America/New_York")
    assert west.locator(".lt-updated time").inner_text() == "2026-12-04"


# ── anchoring ────────────────────────────────────────────────────────────────


def test_a_thread_started_on_a_selection_records_its_passage_and_marks_it(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, REPEATED, 1)
    start_thread(page, "Why from zero?")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    meta = site.forge.stored[1].meta
    assert (meta.quote, meta.heading) == (REPEATED, "Backing off")
    assert meta.prefix == "When the limit is reached it waits; then "
    assert meta.suffix == " again from zero."
    assert site.forge.stored[1].messages[0].body == "Why from zero?"
    marks = page.locator("mark.lt-mark")
    assert marks.all_inner_texts() == [REPEATED]
    assert page.evaluate("document.querySelector('mark.lt-mark').closest('p').textContent").startswith("When the limit")
    assert watched.problems == []


def test_repeats_are_told_apart_by_prefix_and_suffix_even_after_an_edit_around_them(
    site: Site, browser: Browser
) -> None:
    stored(site, REPEATED, prefix="Once the limit is hit it waits; then", suffix="again from zero.")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").wait_for()
    paragraph = page.evaluate("document.querySelector('mark.lt-mark').closest('p').textContent")
    assert paragraph.startswith("When the limit")


def test_threads_on_the_same_and_overlapping_passages_are_each_marked(site: Site, browser: Browser) -> None:
    prefix = "When the limit is reached it waits; then"
    first = stored(site, REPEATED, prefix=prefix, suffix="again from zero.")
    second = stored(site, REPEATED, prefix=prefix, suffix="again from zero.")
    third = stored(site, "counts its calls again", prefix=f"{prefix} the service", suffix="from zero.")
    page, watched = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (3)").wait_for()
    for number, quote in [(first, REPEATED), (second, REPEATED), (third, "counts its calls again")]:
        marks = page.locator(f'mark.lt-mark[data-thread="{number}"]')
        until(lambda marks=marks: marks.count() > 0)
        assert " ".join(marks.all_inner_texts()).split() == quote.split()
    assert watched.problems == []


def test_a_rewritten_passage_falls_back_to_its_heading_then_to_the_top(site: Site, browser: Browser) -> None:
    stored(site, "a sentence since rewritten", heading="Backing off")
    stored(site, "another one gone", heading="A heading gone too")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (2)").click()
    assert page.locator("mark.lt-mark").count() == 0
    panel = page.get_by_role("complementary", name="Threads")
    panel.get_by_role("heading", name="About an earlier version").wait_for()
    items = panel.locator(".lt-thread-link").all_inner_texts()
    assert "under “Backing off”" in items[0]
    assert "under" not in items[1]


def test_a_heading_over_the_passage_limit_is_sent_cut_to_it(site: Site, browser: Browser) -> None:
    long = "Backing off " * 50
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    page.evaluate(f"document.getElementById('backing-off').firstChild.textContent = {json.dumps(long)}")
    select(page, REPEATED, 1)
    start_thread(page, "Under a long heading?")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    assert site.forge.stored[1].meta.heading == long.strip()[: threads.PASSAGE_CHARS].rstrip()


def test_a_selection_running_into_an_island_is_trimmed_at_it(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, "again from zero", through="no thread quotes")
    start_thread(page, "Trimmed?")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    assert site.forge.stored[1].meta.quote == "again from zero."


def test_a_selection_is_kept_within_the_block_it_starts_in(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, "as it goes", through="When the limit")
    start_thread(page, "One block?")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    assert site.forge.stored[1].meta.quote == "as it goes."


# ── the panel's states ───────────────────────────────────────────────────────


def test_no_threads_yet_says_how_to_start_one(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").click()
    page.get_by_role("complementary", name="Threads").get_by_text("No threads on this page yet").wait_for()
    assert page.evaluate("document.activeElement.id") == "lt-panel-title"


def test_loading_shows_until_the_threads_arrive(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    held: list[Route] = []
    page.route("**/api/threads?*", lambda route: held.append(route))
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").click()
    page.get_by_text("Loading threads…").wait_for()
    held[0].continue_()
    page.get_by_text("No threads on this page yet").wait_for()


def test_reading_replying_and_done(site: Site, browser: Browser) -> None:
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then", body="Why **zero**?")
    page, watched = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    panel = page.get_by_role("complementary", name="Threads")
    assert panel.locator(".lt-message-body strong").inner_text() == "zero"
    assert panel.locator(".lt-message-head time").get_attribute("title")
    panel.get_by_label("Reply").fill("Because the window starts again.")
    panel.get_by_role("button", name="Send").click()
    page.get_by_role("status").filter(has_text="Reply sent.").wait_for(state="attached")
    assert site.forge.stored[number].messages[-1].body == "Because the window starts again."
    panel.get_by_role("button", name="Done").click()
    page.get_by_role("status").filter(has_text="Thread closed.").wait_for(state="attached")
    assert site.forge.stored[number].closure is not None
    panel.get_by_text("Closed (done). Writing again reopens it.").wait_for()
    mark = page.locator("mark.lt-mark")
    assert "lt-closed" in (mark.get_attribute("class") or "")
    panel.get_by_label("Reply").fill("One more thing.")
    panel.get_by_role("button", name="Send").click()
    page.get_by_role("status").filter(has_text="Reply sent.").wait_for(state="attached")
    until(lambda: "lt-closed" not in (mark.get_attribute("class") or ""))
    assert watched.problems == []


def test_the_list_says_whose_turn_it_is_and_how_closed_threads_were_closed(site: Site, browser: Browser) -> None:
    waiting = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    answered = stored(site, "a fixed number of calls", prefix="GitHub allows", suffix="an hour, so")
    site.forge.stored[answered] = replace(
        site.forge.stored[answered],
        messages=(*site.forge.stored[answered].messages, Message("claude", "Because…", site.clock())),
    )
    closures = [Closure("done"), Closure("resolved", commit="0123456789abcdef"), Closure("resolved", note="As meant")]
    for closure in closures:
        number = stored(site, REPEATED, prefix="it goes.")
        site.forge.stored[number] = replace(site.forge.stored[number], closure=closure)
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (2)").click()
    panel = page.get_by_role("complementary", name="Threads")
    summaries = panel.locator(".lt-thread-link .lt-muted")
    summaries.first.wait_for()
    assert summaries.all_inner_texts()[:2] == [f"#{waiting} · open · 0 replies", f"#{answered} · your turn · 1 reply"]
    closed = panel.locator("details")
    assert closed.locator("summary").inner_text() == "Closed (3)"
    assert closed.get_attribute("open") is None  # collapsed
    closed.locator("summary").click()
    assert [text.split(" · ")[1] for text in summaries.all_inner_texts()[2:]] == [
        "done",
        "updated in 0123456",
        "resolved: As meant",
    ]
    summaries.nth(3).click()
    panel.get_by_text("Closed (updated in 0123456). Writing again reopens it.").wait_for()


def test_a_failed_done_says_so_and_leaves_the_thread_open(site: Site, browser: Browser) -> None:
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    page.route(f"**/api/threads/{number}/close", lambda route: route.abort(), times=1)
    panel = page.get_by_role("complementary", name="Threads")
    panel.get_by_role("button", name="Done").click()
    alert = panel.get_by_role("alert")
    alert.wait_for()
    assert alert.inner_text() == "You're offline, or the site can't be reached. Try again when you can."
    assert site.forge.stored[number].closure is None
    panel.get_by_role("button", name="Done").click()
    panel.get_by_text("Closed (done). Writing again reopens it.").wait_for()


def test_done_refused_as_unavailable_turns_writing_off_in_the_thread(site: Site, browser: Browser) -> None:
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    body = json.dumps({"error": "GitHub can't be reached"})
    page.route(f"**/api/threads/{number}/close", lambda route: route.fulfill(status=503, body=body), times=1)
    panel = page.get_by_role("complementary", name="Threads")
    panel.get_by_role("button", name="Done").click()
    alert = panel.locator(".lt-error[role=alert]")
    alert.wait_for()
    assert alert.inner_text() == "Threads are unavailable: GitHub can't be reached."
    assert panel.get_by_role("button", name="Done").is_disabled()
    assert panel.get_by_role("button", name="Send").is_disabled()
    assert site.forge.stored[number].closure is None


def test_the_threads_button_opens_and_closes_the_panel_and_focus_follows(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    toggle = page.get_by_role("button", name="Threads (0)")
    panel = page.get_by_role("complementary", name="Threads")
    toggle.click()
    panel.wait_for()
    assert toggle.get_attribute("aria-expanded") == "true"
    assert page.evaluate("document.activeElement.id") == "lt-panel-title"
    toggle.click()
    panel.wait_for(state="hidden")
    assert toggle.get_attribute("aria-expanded") == "false"
    assert page.evaluate("document.activeElement.textContent") == "Threads (0)"
    toggle.click()
    panel.get_by_role("button", name="Close").click()
    panel.wait_for(state="hidden")
    assert page.evaluate("document.activeElement.textContent") == "Threads (0)"


def test_threads_that_fail_to_load_offer_to_try_again(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    page.route("**/api/threads?*", lambda route: route.abort(), times=1)
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").click()
    panel = page.get_by_role("complementary", name="Threads")
    panel.get_by_text("Threads couldn't be loaded: You're offline, or the site can't be reached.").wait_for()
    panel.get_by_role("button", name="Try again").click()
    panel.get_by_text("No threads on this page yet").wait_for()


def test_a_thread_started_before_a_retried_load_is_marked_once(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    page.route("**/api/threads?*", lambda route: route.abort(), times=1)
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, REPEATED, 1)
    start_thread(page, "Before the retry")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    page.get_by_role("button", name="← All threads").click()
    page.get_by_role("button", name="Try again").click()
    page.get_by_role("complementary", name="Threads").get_by_text(f"“{REPEATED}”").wait_for()
    assert page.locator("mark.lt-mark").count() == 1
    assert page.locator("mark.lt-mark mark").count() == 0


@pytest.mark.parametrize(
    ("status", "body", "says", "turned_off"),
    [
        (
            503,
            json.dumps({"error": "GitHub can't be reached"}),
            "Threads are unavailable: GitHub can't be reached. Your text is kept.",
            True,
        ),
        (500, "oops", "Not sent: the service answered 500. Your text is kept: send it again when you can.", False),
    ],
)
def test_a_write_the_service_refuses_says_why(
    site: Site, browser: Browser, status: int, body: str, says: str, turned_off: bool
) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    page.route("**/api/threads", lambda route: route.fulfill(status=status, body=body), times=1)
    select(page, REPEATED)
    start_thread(page, "Refused?")
    panel = page.get_by_role("complementary", name="Threads")
    alert = panel.locator(".lt-error[role=alert]")
    alert.wait_for()
    assert alert.inner_text() == says
    assert page.get_by_label("Your question").input_value() == "Refused?"
    assert panel.get_by_role("button", name="Retry").is_disabled() == turned_off
    select(page, REPEATED)
    page.wait_for_timeout(300)
    assert page.get_by_role("button", name="Discuss", exact=True).is_visible() != turned_off


def test_a_selection_over_the_passage_limit_cant_be_discussed(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    page.evaluate("document.querySelector('[data-lantern-note] p').append(' ' + 'long '.repeat(120))")
    select(page, "long " * 101)
    too_long = page.get_by_role("button", name=f"Select at most {threads.PASSAGE_CHARS} characters to discuss")
    too_long.wait_for()
    assert too_long.is_disabled()
    emoji = "\N{GRINNING FACE}" * 300  # 300 characters as the service counts them, 600 in UTF-16
    page.evaluate("text => document.querySelector('[data-lantern-note] p').append(' ' + text)", emoji)
    select(page, emoji)
    page.get_by_role("button", name="Discuss", exact=True).wait_for()


def test_a_prefix_or_suffix_cut_at_its_length_never_splits_a_character(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    emoji = "\N{GRINNING FACE}" * 40  # 80 UTF-16 units: a cut at an odd count would split one
    page.evaluate("text => document.querySelector('[data-lantern-note] p').append(` ${text} tail ${text}`)", emoji)
    select(page, "tail")
    start_thread(page, "Why?")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    meta = site.forge.stored[1].meta
    assert (meta.prefix, meta.suffix) == ("\N{GRINNING FACE}" * 31 + " ", " " + "\N{GRINNING FACE}" * 31)


def test_a_link_in_a_marked_passage_is_followed_and_the_mark_opens_by_key(site: Site, browser: Browser) -> None:
    stored(site, "a fixed number of calls", prefix="GitHub allows", suffix="an hour, so")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").wait_for()
    link = page.locator('[data-lantern-note] p a[href="#backing-off"]')
    link.click()
    until(lambda: page.url.endswith("#backing-off"))
    link.focus()
    page.keyboard.press("Enter")
    panel = page.get_by_role("complementary", name="Threads")
    assert panel.is_hidden()
    page.locator("mark.lt-mark").focus()
    page.keyboard.press("Enter")
    panel.get_by_role("heading", name="#1").wait_for()


def test_message_times_say_how_long_ago(site: Site, browser: Browser) -> None:
    now = datetime.now(UTC)
    ages = [timedelta(seconds=30), timedelta(minutes=59, seconds=30), timedelta(days=2), timedelta(days=400)]
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    thread = site.forge.stored[number]
    site.forge.stored[number] = replace(thread, messages=tuple(Message(READER, "Hm", now - age) for age in ages))
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    times = page.locator(".lt-message-head time").all_inner_texts()
    assert times == ["just now", "59 minutes ago", "2 days ago", "last year"]


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 800}, {"width": 375, "height": 700}])
def test_discuss_stays_in_reach_with_the_panel_open(site: Site, browser: Browser, viewport: dict[str, int]) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport=viewport)
    page.get_by_role("button", name="Threads (0)").click()
    page.get_by_text("No threads on this page yet").wait_for()
    select(page, REPEATED)
    page.get_by_role("button", name="Discuss", exact=True).click(timeout=2000)
    page.get_by_label("Your question").wait_for()


def test_a_draft_is_kept_until_it_is_sent(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, REPEATED)
    page.get_by_role("button", name="Discuss", exact=True).click()
    page.get_by_label("Your question").fill("Half a thought")
    page.get_by_role("button", name="Close").click()
    select(page, REPEATED)
    page.get_by_role("button", name="Discuss", exact=True).click()
    assert page.get_by_label("Your question").input_value() == "Half a thought"
    page.get_by_role("button", name="Close").click()
    page.evaluate("getSelection().removeAllRanges()")
    page.get_by_role("button", name="Discuss", exact=True).wait_for(state="hidden")
    select(page, "When the limit is reached")
    page.get_by_role("button", name="Discuss", exact=True).click()
    assert page.get_by_label("Your question").input_value() == ""  # each passage has its own draft


def test_the_text_cant_change_while_it_is_being_sent(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    held: list[Route] = []
    page.route("**/api/threads", lambda route: held.append(route), times=1)
    select(page, REPEATED)
    start_thread(page, "Sent once")
    for _ in range(100):  # each wait lets Playwright hand the request to the route
        if held:
            break
        page.wait_for_timeout(50)
    assert not page.get_by_label("Your question").is_editable()  # typing now would be lost with the sent draft
    held[0].continue_()
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")


def test_a_selection_running_past_the_end_of_the_note_can_be_discussed(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    page.evaluate(
        """() => {
          const root = document.querySelector("[data-lantern-note]");
          const range = document.createRange();
          const last = [...root.querySelectorAll("p")].find((p) => p.textContent.startsWith("When the limit"));
          range.setStart(last.firstChild, 0);
          range.setEndAfter(root); // where a triple-click on the note's last block ends
          getSelection().removeAllRanges();
          getSelection().addRange(range);
        }"""
    )
    page.get_by_role("button", name="Discuss", exact=True).click()
    assert page.locator(".lt-panel blockquote").inner_text().startswith("When the limit is reached")


def test_a_failed_send_keeps_the_text_and_offers_retry(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    page.route("**/api/threads", lambda route: route.abort(), times=1)
    select(page, REPEATED)
    start_thread(page, "Will this arrive?")
    alert = page.get_by_role("complementary", name="Threads").get_by_role("alert")
    alert.wait_for()
    assert "Your text is kept" in alert.inner_text()
    assert page.get_by_label("Your question").input_value() == "Will this arrive?"
    focused = "document.activeElement.id"
    assert page.evaluate(focused) == "lt-text"  # back at the text kept, not lost with the replaced button
    page.get_by_role("button", name="Retry").click()
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    assert site.forge.stored[1].messages[0].body == "Will this arrive?"
    assert page.evaluate(focused) == "lt-panel-title"
    page.get_by_role("button", name="Close").click()
    assert page.locator("mark.lt-active").count() == 0
    page.get_by_role("button", name="Threads (1)").click()
    assert page.locator("mark.lt-active").count() == 1  # the thread shown is lit again


def test_too_many_writes_says_when_to_try_again(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    refusal = json.dumps({"error": "20 writes in a minute is the limit: try again at 09:01 UTC"})
    page.route(
        "**/api/threads",
        lambda route: route.fulfill(status=429, content_type="application/json", body=refusal),
        times=1,
    )
    select(page, REPEATED)
    start_thread(page, "Again?")
    alert = page.get_by_role("complementary", name="Threads").get_by_role("alert")
    alert.wait_for()
    assert alert.inner_text() == (
        "Too many writes: 20 writes in a minute is the limit: try again at 09:01 UTC. "
        "Your text is kept: send it again when you can."
    )
    assert page.get_by_role("button", name="Retry").is_enabled()


def test_offline_says_so_and_keeps_the_text(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, REPEATED)
    page.get_by_role("button", name="Discuss", exact=True).click()
    page.get_by_label("Your question").fill("Offline thought")
    page.context.set_offline(True)
    # The browser here may count itself offline from the start, so the events are sent by hand.
    page.evaluate("window.dispatchEvent(new Event('offline'))")
    notice = page.get_by_text("You're offline: threads can't be loaded or sent.")
    notice.wait_for()
    page.get_by_role("button", name="Send").click()
    page.get_by_role("complementary", name="Threads").get_by_role("alert").filter(has_text="offline").wait_for()
    assert page.get_by_label("Your question").input_value() == "Offline thought"
    page.context.set_offline(False)
    page.evaluate("window.dispatchEvent(new Event('online'))")
    notice.wait_for(state="detached")


def test_unavailable_threads_show_a_banner_and_turn_discuss_off(data: Path, browser: Browser) -> None:
    for site in serving(data, with_threads=False):
        page, watched = open_page(browser, f"{site.base}{NOTE_URL}")
        page.get_by_role("button", name="Threads (0)").click()
        banner = "Threads are unavailable: this service has no forge. Reading the page works as usual."
        page.get_by_role("alert").filter(has_text=banner).wait_for()
        select(page, REPEATED)
        page.wait_for_timeout(300)
        assert page.get_by_role("button", name="Discuss", exact=True).count() == 0
        assert page.get_by_role("heading", name="Why limits exist").is_visible()
        assert watched.problems == [
            "Failed to load resource: the server responded with a status of 503 (Service Unavailable)"
        ]


def test_phone_width_puts_the_panel_over_the_bottom_of_the_page(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 375, "height": 700}, has_touch=True)
    page.get_by_role("button", name="Threads (0)").click()
    box = page.get_by_role("complementary", name="Threads").bounding_box()
    assert box is not None
    assert box["width"] == 375
    assert box["y"] + box["height"] == 700
    assert page.evaluate("document.documentElement.scrollWidth") <= 375


# ── accessibility ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("scheme", ["default", "slate"])
def test_the_gallery_and_the_panel_pass_axe(site: Site, browser: Browser, scheme: str) -> None:
    stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    for url in (f"{site.base}/lantern/gallery/", f"{site.base}{NOTE_URL}"):
        page, _ = open_page(browser, url)
        page.evaluate(f"document.body.setAttribute('data-md-color-scheme', '{scheme}')")
        if url.endswith(NOTE_URL):
            page.locator("mark.lt-mark").click()
            page.get_by_label("Reply").wait_for()
        else:
            page.wait_for_selector("div.mermaid")
        kit = {"include": [[".md-content"], [".lt-panel"], [".lt-toolbar"]]}  # the theme's own parts aren't the kit's
        violations = Axe().run(page, context=kit, options={"runOnly": ["wcag2a", "wcag2aa"]}).response["violations"]
        assert [
            (violation["id"], [(node["target"], node["failureSummary"]) for node in violation["nodes"]])
            for violation in violations
        ] == []
