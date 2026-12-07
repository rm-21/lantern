"""The kit and the thread card in a real browser, served with the service's own headers (DESIGN.md §13).

The site is built once with the real checker and Zensical, and served by ``make_server`` over a
fake forge. Playwright drives Chromium; axe checks accessibility.
"""

import base64
import hashlib
import itertools
import json
import re
import shutil
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

import pytest
from axe_playwright_python.sync_playwright import Axe
from helpers import GALLERY, NOTE_ID, Clock, FakeForge, clone_at, free_port, note, project_file, serve_app, write
from playwright.sync_api import (
    Browser,
    ConsoleMessage,
    FloatRect,
    Locator,
    Page,
    Playwright,
    Request,
    Route,
    expect,
    sync_playwright,
)

from lantern.check import check, errors, folder_tree, load_manifest
from lantern.forge.base import READER, Closure, Message, Thread, ThreadMeta
from lantern.service import build_loop, threads
from lantern.service.headers import CONTENT_SECURITY_POLICY
from lantern.site.model import build_model, write_note_index
from lantern.site.zensical import SITE_DIR, _list_for_offline, render

NOTE_KEY = f"orbit/{NOTE_ID}"
NOTE_URL = "/orbit/limits/"
GALLERY_URL = "/orbit/gallery/"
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
            "orbit/gallery.md": note(GALLERY, note_id="01JF3K8V2N", title="Gallery"),
            "orbit/assets/calls.csv": "hour,calls\n09:00,120\n10:00,180\n11:00,90\n",
        },
    )
    tree = folder_tree(space)
    assert errors(check(tree, tree.paths(), load_manifest())) == []
    model = build_model(space, {PurePosixPath("orbit/limits.md"): UPDATED, PurePosixPath("orbit/gallery.md"): UPDATED})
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
    """A new page, in a context of its own, whose requests outside ``origin`` and errors are watched.

    The offline copy's service worker is blocked unless ``service_workers="allow"`` is passed: requests it
    answers bypass ``page.route``, which many tests use, and saving the site would slow every test.
    """
    context.setdefault("service_workers", "block")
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


def draw_charts(page: Page) -> None:
    """Scroll each chart into view, where it is drawn, and wait until every one is."""
    for figure in page.locator("figure.lt-chart").all():
        figure.scroll_into_view_if_needed()
    # Counted against the figures: before the kit makes the canvases there are none, and every() of none holds.
    until(
        lambda: page.evaluate(
            """(() => {
              const canvases = [...document.querySelectorAll('.lt-chart-box canvas')];
              return canvases.length === document.querySelectorAll('figure.lt-chart').length
                && canvases.every(c => window.Chart && Chart.getChart(c));
            })()"""
        )
    )


def settled(page: Page) -> None:
    """Wait until every animation with an end has ended and the page has stopped scrolling.

    What is measured is then where things come to rest. The flame's flicker runs for ever, so only
    animations with a set number of runs are waited for; a smooth scroll is no animation, so it is
    over once the page is where it was a few frames before.
    """
    still = """() => new Promise(done => {
      const at = [scrollX, scrollY];
      const ended = document.getAnimations().every(a => a.playState !== 'running'
        || a.effect?.getComputedTiming().iterations === Infinity);
      let frames = 3;
      const tick = () => --frames ? requestAnimationFrame(tick) : done(ended && scrollX === at[0] && scrollY === at[1]);
      requestAnimationFrame(tick);
    })"""
    until(lambda: page.evaluate(still))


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
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    page.wait_for_selector("div.mermaid")
    assert page.locator("pre.mermaid").count() == 0
    assert page.locator(".lt-chart-box canvas").count() == 4
    draw_charts(page)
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
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    draw_charts(page)
    drawn = page.evaluate(
        """[...document.querySelectorAll('.lt-chart-box canvas')].map(canvas => {
          const chart = Chart.getChart(canvas);
          const { config, options } = chart;
          const first = config.data.datasets[0];
          return [config.type, first.data, first.ltShade, options.plugins.legend.display, options.scales.x.type,
                  options.scales.y.title.text, canvas.getAttribute('aria-label'), config.plugins.map(p => p.id)];
        })"""
    )
    sketched = ["ltRough"]  # the marks are drawn by hand, with rough.js
    assert drawn == [
        ["line", [120, 150, 135, 170, 160], 0, True, "category", "Requests", "Requests per day", sketched],
        ["bar", [12, 8, 5], 0, False, "category", "Notes", "Notes per project", sketched],
        ["line", [40, 55, None, 70, 76], 0.6, False, "category", "Hits", "Cache hits", sketched],
        [
            "scatter",
            [{"x": 100, "y": 0.4}, {"x": 250, "y": 0.9}, {"x": 400, "y": 1.3}, {"x": 600, "y": 2.4}],
            0,
            False,
            "linear",
            "Seconds",
            "Size against build time",
            sketched,
        ],
    ]


def test_a_chart_fills_the_width_of_the_text(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    draw_charts(page)
    widths = page.evaluate(
        """[...document.querySelectorAll('figure.lt-chart')].map(figure =>
          [figure.getBoundingClientRect().width, figure.parentElement.getBoundingClientRect().width])"""
    )
    assert widths
    assert all(figure == column for figure, column in widths)  # the theme's figures shrink to fit


def test_charts_and_drawings_follow_a_switch_between_light_and_dark(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    draw_charts(page)
    line = "Chart.getChart(document.querySelector('.lt-chart-box canvas')).data.datasets[0].borderColor"
    first = "Chart.getChart(document.querySelector('.lt-chart-box canvas'))"
    page.evaluate(f"window.drawnFirst = {first}")
    series = "getComputedStyle(document.body).getPropertyValue('--lt-series-1').trim()"
    drawing = "document.querySelector('#gallery-merge canvas').toDataURL()"
    light, before = page.evaluate(line), page.evaluate(drawing)
    assert light == page.evaluate(series)
    page.evaluate("document.body.setAttribute('data-md-color-scheme', 'slate')")
    until(lambda: page.evaluate(line) == page.evaluate(series) != light)
    assert page.evaluate(f"{first} === window.drawnFirst")  # recoloured in place, not drawn and grown in again
    assert page.evaluate(f"{first}.options.animation !== false")  # so hover still glides between points
    until(lambda: page.evaluate(drawing) != before)
    assert watched.problems == []


def test_checklists_tick_in_the_kits_colours_and_each_box_is_named(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    colours = """() => {
      const token = name => getComputedStyle(document.body).getPropertyValue(name).trim();
      const probe = document.createElement('span');
      document.body.append(probe);
      const rgb = name => { probe.style.color = token(name); return getComputedStyle(probe).color; };
      const ticks = [...document.querySelectorAll('.task-list-indicator')]
        .map(tick => getComputedStyle(tick, '::before').backgroundColor);
      const tokens = [rgb('--lt-accent'), rgb('--lt-faint'), rgb('--lt-faint')];
      probe.remove();
      return [ticks, tokens];
    }"""
    seen = []
    for scheme in ("default", "slate"):
        page.evaluate(f"document.body.setAttribute('data-md-color-scheme', '{scheme}')")
        ticks, tokens = page.evaluate(colours)
        assert ticks == tokens  # the done item, then the one still to do and the step inside it
        seen.append(ticks)
    assert seen[0] != seen[1]
    boxes = page.locator(".task-list-item input[type=checkbox]")
    names = [boxes.nth(n).get_attribute("aria-label") for n in range(boxes.count())]
    assert names == ["A checklist item done", "and one still to do", "with a step inside it"]
    assert watched.problems == []


def test_a_text_diagram_in_box_drawing_lines_up_with_plain_characters(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    widths = """async () => {
      await document.fonts.ready;
      const block = [...document.querySelectorAll('pre code')].find(code => code.textContent.includes('┌'));
      const measure = text => {
        const line = document.createElement('span');
        line.textContent = text;
        block.append(line);
        const width = line.getBoundingClientRect().width;
        line.remove();
        return width;
      };
      const lines = [...document.querySelectorAll('pre > code')].map(code => {
        const style = getComputedStyle(code);
        return [code.classList.contains('lt-drawing'), parseFloat(style.lineHeight) / parseFloat(style.fontSize)];
      });
      return [measure('┌──────┐  ┌────┐'), measure('+------+  +----+'), lines];
    }"""
    boxed, plain, lines = page.evaluate(widths)
    assert boxed == pytest.approx(plain, abs=0.5)
    # its lines are as tall as the strokes, so they join; other code keeps its spacing
    assert [(drawing, round(height, 2)) for drawing, height in lines] == [(False, 1.6), (True, 1.3)]
    assert watched.problems == []


def test_every_scrollbar_is_thin_and_faint(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    scrollbars = """() => {
      const faint = getComputedStyle(document.body).getPropertyValue('--lt-faint').trim();
      const probe = document.createElement('i');
      probe.style.color = faint;
      document.body.append(probe);
      const ink = getComputedStyle(probe).color;
      probe.remove();
      const all = [document.documentElement, ...document.body.querySelectorAll('*')];
      return [
        [...new Set(all.map(e => getComputedStyle(e).scrollbarWidth))],
        getComputedStyle(document.documentElement).scrollbarColor,
        `${ink} rgba(0, 0, 0, 0)`,
      ];
    }"""
    widths, page_colours, faint = page.evaluate(scrollbars)
    assert widths == ["thin"]
    assert page_colours == faint


def test_a_foldable_callout_wears_the_kits_chevron_not_the_themes_icon(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    callout = """() => {
      const details = document.createElement('details');
      details.className = 'note';  // as `??? note` writes it
      details.innerHTML = '<summary>A note</summary><p>Text.</p>';
      document.querySelector('article.md-typeset').append(details);
      const icon = getComputedStyle(details.querySelector('summary'), '::before');
      return [icon.maskImage, icon.backgroundColor, icon.borderRightStyle];
    }"""
    assert page.evaluate(callout) == ["none", "rgba(0, 0, 0, 0)", "solid"]


def test_a_foldable_section_slides_open_and_shut_without_a_jump(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    summary = page.locator(".md-typeset details > summary").first
    summary.scroll_into_view_if_needed()
    outer = "s => s.getBoundingClientRect().height + parseFloat(getComputedStyle(s).marginBottom)"
    # Each frame's time is kept with its height: a busy machine drops frames, and a step over two frames
    # is twice as long without being a jump. Speeds, in pixels a frame of 60 a second, are what is compared.
    record = """d => new Promise(done => {
      const frames = [[performance.now(), d.getBoundingClientRect().height]], start = frames[0][0];
      const tick = (now) => {
        frames.push([now, d.getBoundingClientRect().height]);
        now - start < 700 ? requestAnimationFrame(tick) : done(frames);
      };
      requestAnimationFrame(tick);
    })"""
    closed = summary.evaluate(outer)
    for _ in ("open", "shut"):
        frames = page.locator(".md-typeset details").first.evaluate(
            f"d => {{ const moving = ({record})(d); d.querySelector('summary').click(); return moving }}"
        )
        moves = [(abs(b - a), t2 - t1) for (t1, a), (t2, b) in itertools.pairwise(frames) if abs(b - a) > 0.05]
        speeds = [step / max(took, 1) * 1000 / 60 for step, took in moves]
        assert len(moves) > 5, moves  # it moved over several frames
        assert speeds[0] > speeds[1] - 2, speeds  # easing out from the first frame: no jump before the slide
        assert moves[-1][0] < 1, moves  # and settled, rather than jumping at the end
        assert summary.evaluate(outer) == closed  # only the body slides; the summary keeps its size


def test_a_switch_between_light_and_dark_is_instant_everywhere(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    colors = """async () => {
      const link = document.querySelector('.md-typeset a');
      const icon = document.querySelector('.md-sidebar--primary [data-md-level="0"] > ul > li > a');
      const now = () => [getComputedStyle(link).color, getComputedStyle(icon, '::before').backgroundColor];
      document.body.setAttribute('data-md-color-scheme', 'slate');
      await new Promise(requestAnimationFrame);
      const first = now();
      await new Promise(done => setTimeout(done, 400));
      return [first, now()];
    }"""
    first, settled = page.evaluate(colors)
    assert first == settled  # no fade, a link's or a rail icon's, trailing behind the rest of the page


def test_the_logos_flame_goes_out_while_the_reader_is_away_and_lights_on_their_return(
    site: Site, browser: Browser
) -> None:
    page, _ = watched_page(browser, site.base)
    page.clock.install()
    page.goto(f"{site.base}/")
    idle = "document.documentElement.hasAttribute('data-lt-idle')"
    page.clock.fast_forward("01:50")
    assert not page.evaluate(idle)
    page.mouse.move(100, 300)  # input restarts the wait
    page.clock.fast_forward("01:50")
    assert not page.evaluate(idle)
    page.clock.fast_forward("00:20")
    assert page.evaluate(idle)
    flame = page.locator(".md-header .lt-logo .flame")
    page.clock.resume()
    expect(flame).to_have_css("opacity", "0")  # gone out
    page.mouse.move(200, 300)
    assert not page.evaluate(idle)
    expect(flame).to_have_css("opacity", "1")  # alight again
    hide = """hidden => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
      document.dispatchEvent(new Event('visibilitychange'));
    }"""
    page.evaluate(hide, True)
    assert page.evaluate(idle)  # out at once in a background tab
    page.evaluate(hide, False)
    assert not page.evaluate(idle)  # and alight when the reader comes back to it


@pytest.mark.parametrize("width", [1280, 375])
def test_the_logos_flame_flickers_in_bursts_and_stands_still_between_them(
    site: Site, browser: Browser, width: int
) -> None:
    page, _ = watched_page(browser, site.base, viewport={"width": width, "height": 800})
    page.clock.install()
    page.goto(f"{site.base}/")
    flickering = "document.documentElement.hasAttribute('data-lt-flicker')"
    running = """[...document.querySelectorAll('.lt-logo')].flatMap(logo => logo.getAnimations({ subtree: true }))
      .filter(a => a.animationName === 'lt-flicker' || a.animationName === 'lt-glow').length"""
    assert page.evaluate(flickering)  # as the page opens
    assert page.evaluate(running) > 0
    page.clock.fast_forward("00:03")
    assert not page.evaluate(flickering)
    assert page.evaluate(running) == 0  # still: no animation, so no frames drawn
    page.clock.fast_forward("00:12")
    assert not page.evaluate(flickering)  # at least 15 s between bursts
    page.clock.fast_forward("00:08")
    assert page.evaluate(flickering)  # and at most 20
    page.clock.fast_forward("00:03")
    assert not page.evaluate(flickering)
    page.locator(".md-logo:visible").first.hover()
    assert page.evaluate(flickering)  # hovered, it flickers at once
    page.clock.fast_forward("00:03")
    page.mouse.move(width // 2, 400)
    page.clock.fast_forward("01:50")  # the reader goes away: two minutes since the last input
    page.clock.fast_forward("00:20")
    assert page.evaluate("document.documentElement.hasAttribute('data-lt-idle')")
    page.clock.fast_forward("01:00")
    assert not page.evaluate(flickering)  # out, it never flickers
    page.mouse.move(width // 2, 300)
    assert page.evaluate(flickering)  # lit again, it flickers


@pytest.mark.parametrize("width", [1280, 375])
def test_the_thread_card_rises_and_sinks_and_on_a_phone_the_toolbar_moves_with_it(
    site: Site, browser: Browser, width: int
) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": width, "height": 800})
    toggle = page.locator(".lt-toolbar .lt-button", has_text="Threads")
    expect(page.locator(".lt-toolbar")).to_have_css("animation-name", "none")  # still as the page loads
    record = """async button => {
      const card = document.querySelector('.lt-card'), bar = document.querySelector('.lt-toolbar'), seen = [];
      button.click();
      for (let i = 0; i < 30; i++) {
        await new Promise(requestAnimationFrame);
        const box = bar.getBoundingClientRect();
        seen.push([getComputedStyle(card).transform, getComputedStyle(card).opacity,
                   Math.round(box.right), getComputedStyle(bar).opacity]);
      }
      return seen;
    }"""
    for _ in ("open", "shut"):
        frames = toggle.evaluate(record)
        slides = {transform for transform, *_ in frames if transform != "none"}
        fades = {opacity for _, opacity, *_ in frames if opacity not in ("0", "1")}
        assert len(slides) > 3, frames  # it slides over several frames, both ways
        assert len(fades) > 3, frames  # and fades
        if width > 600:  # the card opens over the page: the toolbar stays where it is
            assert len({right for *_, right, _ in frames}) == 1, frames
        else:  # it moves between the bottom and the top of the screen, fading in where it lands
            assert len({bar for *_, bar in frames if bar not in ("0", "1")}) > 3, frames


@pytest.mark.parametrize("width", [375, 768, 959])
def test_the_threads_button_keeps_clear_of_the_page_contents_button(site: Site, browser: Browser, width: int) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": width, "height": 800})
    overlap = """() => {
      const a = document.querySelector('.lt-toolbar').getBoundingClientRect();
      const b = document.querySelector('.md-sidebar-button').getBoundingClientRect();
      return b.width > 0 && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
    }"""
    assert page.locator(".md-sidebar-button").is_visible()  # below the wide layout, the theme shows it
    assert not page.evaluate(overlap)
    page.locator(".lt-toolbar .lt-button", has_text="Threads").click()
    expect(page.locator(".lt-card")).to_be_visible()
    shut = page.locator(".lt-card").get_by_role("button", name="Close")
    shut.click()
    expect(page.locator(".lt-card")).to_be_hidden()
    assert not page.evaluate(overlap)  # nor after the card has been open


def test_discuss_and_send_are_drawn_in_the_accent_colours(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    select(page, "GitHub allows")
    discuss = page.get_by_role("button", name="Discuss", exact=True)
    discuss.click()
    accent = page.evaluate(
        "['--lt-accent', '--lt-on-accent'].map(name => { const probe = document.createElement('i');"
        " probe.style.color = `var(${name})`; document.body.append(probe);"
        " const colour = getComputedStyle(probe).color; probe.remove(); return colour; })"
    )
    for button in (discuss, page.get_by_role("button", name="Send")):
        drawn = button.evaluate("b => [getComputedStyle(b).backgroundColor, getComputedStyle(b).color]")
        assert drawn == accent


@pytest.mark.parametrize("width", [1280, 375])
def test_the_text_box_grows_only_downwards_and_stays_in_the_card(site: Site, browser: Browser, width: int) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": width, "height": 800})
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    expect(box).to_have_css("resize", "vertical")
    box.evaluate("t => { t.style.width = '3000px'; t.style.height = '3000px'; }")  # what dragging its corner sets
    inside = """() => {
      const box = document.querySelector('.lt-card textarea').getBoundingClientRect();
      const body = document.querySelector('.lt-card-body').getBoundingClientRect();
      return [box.left >= body.left, box.right <= body.right, box.height <= innerHeight / 2 + 1];
    }"""
    assert page.evaluate(inside) == [True, True, True]


def first_line_middle(element: Locator) -> float:
    """Where the middle of an element's first line of text sits on the page, in pixels from the top."""
    return element.evaluate(
        """element => {
          const text = document.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode();
          const letter = document.createRange();
          letter.setStart(text, 0);
          letter.setEnd(text, 1);
          const box = letter.getBoundingClientRect();
          return box.top + box.height / 2;
        }"""
    )


def card_box(page: Page) -> FloatRect:
    card = page.locator(".lt-card")
    expect(card).to_have_css("opacity", "1")
    settled(page)  # risen, and moved to where it goes
    box = card.bounding_box()
    assert box is not None
    return box


def test_a_threads_card_opens_just_under_its_passage_and_a_press_outside_or_escape_closes_it(
    site: Site, browser: Browser
) -> None:
    stored(site, "GitHub allows", suffix="a fixed number of calls")  # no link in it: a click on one follows it
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    mark = page.locator(".lt-mark").first
    mark.click()
    card_box(page)
    passage, card = mark.bounding_box(), card_box(page)
    assert passage is not None
    assert card["y"] == pytest.approx(passage["y"] + passage["height"] + 8, abs=3)  # just under the passage
    assert card["x"] == pytest.approx(passage["x"], abs=3)  # level with its start
    assert card["y"] + card["height"] <= 800  # and on the screen
    page.get_by_label("Reply").click()  # a press inside it, or on its toolbar, leaves it open
    page.locator(".lt-toolbar").dispatch_event("pointerdown")
    assert page.locator(".lt-card").evaluate("card => !card.hidden")  # visible alone would pass while it fades
    page.locator("h1").click()  # anywhere outside it
    expect(page.locator(".lt-card")).to_be_hidden()
    expect(page.locator(".lt-mark.lt-active")).to_have_count(0)
    mark.click()
    card_box(page)
    page.get_by_label("Reply").fill("draft")
    page.keyboard.press("Escape")
    expect(page.locator(".lt-card")).to_be_hidden()
    assert page.evaluate("document.activeElement.textContent").startswith("Threads")
    page.locator(".lt-toolbar .lt-button:not(.lt-primary)").click()  # Threads (n) opens the list, not the last view
    expect(page.locator(".lt-card .lt-threads")).to_be_visible()
    page.keyboard.press("Escape")
    mark.click()
    expect(page.get_by_label("Reply")).to_have_value("draft")  # what was written is kept


def test_the_card_stands_off_the_page_in_both_schemes_and_its_symbol_buttons_line_up_with_the_text(
    site: Site, browser: Browser
) -> None:
    stored(site, "GitHub allows", suffix="a fixed number of calls")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    page.locator(".lt-toolbar .lt-button", has_text="Threads").click()
    card = page.locator(".lt-card")
    back = card.get_by_role("button", name="All threads")
    expect(back).to_be_hidden()  # the list is where it goes back to
    expect(card.get_by_role("heading", name="Threads")).to_have_css("width", "1px")  # the title, for screen readers
    expect(card.locator(".lt-card-head h3")).to_be_hidden()  # no number over the list: Close sits beside it
    settled(page)
    close = card.get_by_role("button", name="Close").bounding_box()
    first = card.locator(".lt-thread-link").first.bounding_box()
    assert close is not None
    assert first is not None
    assert first_line_middle(card.locator(".lt-quote").first) == pytest.approx(close["y"] + close["height"] / 2, abs=2)
    assert first["x"] + first["width"] <= close["x"]  # beside the first thread's text, and clear of its box
    page.locator(".lt-mark").first.click()
    expect(back).to_be_visible()
    expect(card.get_by_role("heading", name="#1")).to_be_visible()
    # The drawings at either end of the head and the format row line up with the text below them.
    edges = page.evaluate(
        """() => {
          const box = (selector) => document.querySelector(selector).getBoundingClientRect();
          return [box('.lt-card-head [aria-label="All threads"] svg').left, box(".lt-format svg").left,
                  box(".lt-card blockquote").left, box(".lt-card textarea").left,
                  box('.lt-card-head [aria-label="Close"] svg').right, box(".lt-card textarea").right];
        }"""
    )
    back_left, format_left, quote_left, box_left, close_right, box_right = edges
    assert back_left == pytest.approx(quote_left, abs=1)
    assert format_left == pytest.approx(box_left, abs=1)
    assert close_right == pytest.approx(box_right, abs=1)
    for name in ("All threads", "Close", "Send", "Attach", "Done", "Bold", "Italics", "List"):
        button = card.get_by_role("button", name=name, exact=True)
        expect(button).to_have_text("")  # a symbol, named by its label
        expect(button.locator("svg path")).to_have_attribute("d", re.compile(r"^[Mm]"))  # drawn, not d="undefined"
        assert button.get_attribute("title"), name  # and its name on hover
    background = "element => getComputedStyle(element).backgroundColor"
    for scheme in ("default", "slate"):
        page.evaluate(f"document.body.setAttribute('data-md-color-scheme', '{scheme}')")
        assert card.evaluate(background) != page.locator("body").evaluate(background), scheme
    back.click()
    expect(card.locator(".lt-threads")).to_be_visible()
    expect(back).to_be_hidden()


def test_a_new_threads_card_opens_under_the_selection_and_moves_to_its_passage(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    select(page, "the service counts its calls", 1)
    page.get_by_role("button", name="Discuss", exact=True).click()
    card = card_box(page)
    # Each passage measured in the same frame as the card: the page may still be scrolling to show it whole.
    chosen = page.evaluate(
        """() => {
          const r = getSelection().getRangeAt(0).getBoundingClientRect();
          return [r.left, document.querySelector('.lt-card').getBoundingClientRect().top - r.bottom];
        }"""
    )
    assert chosen[1] == pytest.approx(8, abs=3)  # just under the selection
    assert card["x"] == pytest.approx(min(chosen[0], 1280 - card["width"] - 8 - 15), abs=20)  # kept on the page
    page.get_by_label("Your question").fill("Again?")
    page.get_by_role("button", name="Send").click()
    page.get_by_text("Again?").wait_for()
    card_box(page)
    under = page.evaluate(
        "() => document.querySelector('.lt-card').getBoundingClientRect().top"
        " - document.querySelector('.lt-mark').getBoundingClientRect().bottom"
    )
    assert under == pytest.approx(8, abs=3)  # moved to just under its passage


def test_the_list_opens_over_the_toolbar_and_on_a_phone_the_card_is_a_sheet(site: Site, browser: Browser) -> None:
    stored(site, "a fixed number of calls", prefix="GitHub allows", suffix="an hour, so")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    page.locator(".lt-toolbar .lt-button", has_text="Threads").click()
    card, bar = card_box(page), page.locator(".lt-toolbar").bounding_box()
    assert bar is not None
    assert card["y"] + card["height"] <= bar["y"]  # over the toolbar, clear of it
    assert card["x"] + card["width"] == pytest.approx(bar["x"] + bar["width"], abs=2)
    page.set_viewport_size({"width": 375, "height": 800})
    page.locator(".lt-thread-link").click()
    sheet = card_box(page)
    assert (sheet["x"], sheet["width"]) == (0, 375)
    assert sheet["y"] + sheet["height"] == pytest.approx(800, abs=1)  # over the bottom of the screen


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_a_picked_file_is_sent_linked_from_the_text_and_shown_in_the_message(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    box.fill("Look:")
    page.locator(".lt-file-input").set_input_files(
        files=[{"name": "chart.png", "mimeType": "image/png", "buffer": PNG}]
    )
    name = f"{hashlib.sha256(PNG).hexdigest()}.png"
    expect(box).to_have_value(f"Look: ![chart.png](/api/files/{name}) ")
    assert site.forge.files == {name: PNG}
    page.locator(".lt-file-input").set_input_files(
        files=[{"name": "notes.log", "mimeType": "", "buffer": b"line one\n"}]
    )
    log = f"{hashlib.sha256(b'line one\n').hexdigest()}.txt"
    expect(box).to_have_value(f"Look: ![chart.png](/api/files/{name}) [notes.log](/api/files/{log}) ")
    page.locator(".lt-file-input").set_input_files(  # a type the browser guessed yields to the extension
        files=[{"name": "table.csv", "mimeType": "application/vnd.ms-excel", "buffer": b"a,b\n"}]
    )
    table = f"{hashlib.sha256(b'a,b\n').hexdigest()}.csv"
    expect(box).to_have_value(
        f"Look: ![chart.png](/api/files/{name}) [notes.log](/api/files/{log}) [table.csv](/api/files/{table}) "
    )
    box.fill("")
    page.locator(".lt-file-input").set_input_files(files=[{"name": "[]", "mimeType": "text/plain", "buffer": b"x"}])
    expect(box).to_have_value(f"[file](/api/files/{hashlib.sha256(b'x').hexdigest()}.txt) ")  # never an empty link
    box.fill(f"Look: ![chart.png](/api/files/{name}) [notes.log](/api/files/{log}) ")
    page.get_by_role("button", name="Send").click()
    shown = page.locator(".lt-message-body a > img")
    expect(shown).to_have_attribute("src", f"/api/files/{name}")
    assert (
        shown.evaluate("image => image.decode().then(() => image.naturalWidth)") == 1
    )  # served, and allowed by the page's policy
    expect(page.locator(".lt-message-body a", has_text="notes.log")).to_have_attribute("href", f"/api/files/{log}")
    assert site.forge.files[table] == b"a,b\n"


def test_a_pasted_screenshot_is_attached_and_a_file_not_taken_is_refused(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    box.evaluate(
        """(box, bytes) => {
          const data = new DataTransfer();
          data.items.add(new File([new Uint8Array(bytes)], "image.png", { type: "image/png" }));
          box.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
        }""",
        list(PNG),
    )
    expect(box).to_have_value(f"![screenshot](/api/files/{hashlib.sha256(PNG).hexdigest()}.png) ")
    page.locator(".lt-file-input").set_input_files(
        files=[{"name": "logo.svg", "mimeType": "image/svg+xml", "buffer": b"<svg/>"}]
    )
    expect(page.locator(".lt-card .lt-error")).to_have_text(
        "Not attached: logo.svg isn't a kind taken: "
        "send .png, .jpg, .jpeg, .webp, .gif, .pdf, .txt, .log, .md, .csv or .json."
    )
    assert len(site.forge.files) == 1
    assert page.get_by_role("button", name="Send").is_enabled()  # the text can still be sent


def test_a_file_lands_in_the_form_it_was_attached_in_though_another_is_open_when_it_arrives(
    site: Site, browser: Browser
) -> None:
    stored(site, "GitHub allows", suffix="a fixed number of calls")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    held: list[Route] = []
    page.route("**/api/files", lambda route: held.append(route))  # the upload waits
    select(page, "the service counts its calls", 1)
    page.get_by_role("button", name="Discuss", exact=True).click()
    page.locator(".lt-file-input").set_input_files(
        files=[{"name": "chart.png", "mimeType": "image/png", "buffer": PNG}]
    )
    page.wait_for_function("document.querySelector('.lt-card .lt-muted')?.textContent === 'Attaching a file…'")
    page.evaluate("getSelection().removeAllRanges()")
    page.locator(".lt-mark").first.click()  # the thread's reply box: as empty as the question's was
    expect(page.get_by_label("Reply")).to_have_value("")
    with page.expect_response("**/api/files"):
        held[0].continue_()
    page.wait_for_timeout(200)  # the page puts the link in once it has read the answer
    expect(page.get_by_label("Reply")).to_have_value("")  # not given the question's file
    page.keyboard.press("Escape")
    select(page, "the service counts its calls", 1)
    page.get_by_role("button", name="Discuss", exact=True).click()
    expect(page.get_by_label("Your question")).to_have_value(
        f"![chart.png](/api/files/{hashlib.sha256(PNG).hexdigest()}.png) "
    )


def test_the_text_box_continues_and_indents_lists_and_ends_them_on_an_empty_item(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    box.click()
    keys = page.keyboard
    keys.type("Steps:")
    keys.press("Enter")  # not in a list: a new line, nothing more
    keys.type("- one")
    keys.press("Enter")
    keys.type("two")
    keys.press("Enter")
    keys.press("Tab")
    keys.type("under two")
    keys.press("Enter")
    keys.type("and again")
    keys.press("Enter")
    keys.press("Shift+Tab")
    keys.type("three")
    keys.press("Enter")
    keys.press("Enter")  # an empty item ends the list
    keys.type("Then:")
    expect(box).to_have_value("Steps:\n- one\n- two\n  - under two\n  - and again\n- three\nThen:")
    box.fill("")
    keys.type("1. first")
    keys.press("Enter")
    keys.type("second")
    keys.press("Enter")
    keys.press("Tab")  # a numbered item nested starts its own list at 1
    keys.type("a")
    keys.press("Enter")
    keys.type("b")
    keys.press("Enter")
    keys.press("Shift+Tab")  # and out again, it follows the item it was under
    keys.type("third")
    keys.press("Home")
    keys.press("Enter")  # before the marker: a plain new line
    expect(box).to_have_value("1. first\n2. second\n   1. a\n   2. b\n\n3. third")
    focused = "document.activeElement.id"
    box.fill("- only")
    keys.press("Tab")  # nothing above to go under: Tab moves on, as it does outside a list
    assert page.evaluate(focused) != "lt-text"
    choose = "([start, end]) => document.getElementById('lt-text').setSelectionRange(start, end)"
    for text, key, start, end in (
        ("- top", "Shift+Tab", 5, 5),  # as far out as it goes
        ("- a\n  - b", "Tab", 9, 9),  # under a already, and nothing at its level to go under
        ("- a\n- b\n- c", "Tab", 4, 11),  # over more than one line
        ("plain", "Shift+Tab", 5, 5),
    ):
        box.fill(text)
        page.evaluate(choose, [start, end])
        keys.press(key)
        assert page.evaluate(focused) != "lt-text", text
        expect(box).to_have_value(text)
        box.focus()
    box.fill("1. a\n   1. x\n2. y")
    keys.press("Tab")  # under a, after the item already there
    expect(box).to_have_value("1. a\n   1. x\n   2. y")
    for key in ("Control+Enter", "Alt+Enter", "Control+Tab", "Alt+Tab"):
        box.fill("- one\n- two")
        keys.press(key)  # with another modifier, the key is the browser's
        assert "two\n-" not in box.input_value(), key  # no next item
        assert "\n  - two" not in box.input_value(), key  # nor nested
        box.focus()
    box.fill("- one")
    box.evaluate(
        """box => box.dispatchEvent(
          new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true }),
        )"""
    )  # Enter that picks a word in an input method's list is the input method's
    expect(box).to_have_value("- one")
    box.fill("- one")
    keys.press("Shift+Enter")  # a line in the same item
    keys.type("more")
    expect(box).to_have_value("- one\nmore")


def test_the_text_box_makes_bold_italics_and_links_and_undo_takes_them_back(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    choose = "([start, end]) => document.getElementById('lt-text').setSelectionRange(start, end)"
    chosen = "(box => box.value.slice(box.selectionStart, box.selectionEnd))(document.getElementById('lt-text'))"
    box.fill("make it bold ")
    page.evaluate(choose, [8, 13])  # with the space a double-click takes
    page.keyboard.press("Control+b")
    expect(box).to_have_value("make it **bold** ")
    assert page.evaluate(chosen) == "bold"
    page.keyboard.press("Control+b")  # again: off
    expect(box).to_have_value("make it bold ")
    page.keyboard.press("Meta+i")
    expect(box).to_have_value("make it *bold* ")
    page.keyboard.press("Control+b")  # italics made bold too
    expect(box).to_have_value("make it ***bold*** ")
    page.keyboard.press("Control+z")
    page.keyboard.press("Control+z")
    expect(box).to_have_value("make it bold ")  # each a step Undo takes back
    box.fill("make it bold")
    page.evaluate(choose, [7, 12])  # the space before it too
    for key in ("Control+Shift+b", "Control+Alt+b"):
        page.keyboard.press(key)  # with another modifier, the key is the browser's
        expect(box).to_have_value("make it bold")
    page.keyboard.press("Control+b")
    expect(box).to_have_value("make it **bold**")
    box.fill("**bold**")
    page.evaluate(choose, [2, 6])
    page.keyboard.press("Control+i")  # bold's stars aren't italics'
    expect(box).to_have_value("***bold***")
    page.keyboard.press("Control+i")  # and off again, from bold and italics both
    expect(box).to_have_value("**bold**")
    box.fill("")
    page.keyboard.press("Control+i")
    page.keyboard.type("x")
    expect(box).to_have_value("*x*")
    paste = """([text, start, end]) => {
      const box = document.getElementById("lt-text");
      box.setSelectionRange(start, end);
      const data = new DataTransfer();
      data.setData("text/plain", text);
      box.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
    }"""
    box.fill("see the [old] docs")
    page.evaluate(paste, [" https://example.com/a_(b) ", 4, 13])
    expect(box).to_have_value("see [the \\[old\\]](https://example.com/a_%28b%29) docs")  # each bracket escaped
    box.fill("see docs here")
    page.evaluate(paste, ["https://example.com/", 4, 9])  # the space a double-click takes stays outside
    expect(box).to_have_value("see [docs](https://example.com/) here")
    box.fill("C:\\ and more")
    page.evaluate(paste, ["https://example.com/", 0, 3])
    expect(box).to_have_value(
        "[C:\\\\](https://example.com/) and more"
    )  # a backslash at the end can't escape the bracket
    for text, start, end in (("https://example.com/", 0, 0), ("not a link", 0, 3), ("https://example.com/", 0, 9)):
        box.fill("see it\nhere")
        page.evaluate(paste, [text, start, end])  # no text chosen, not a link, or over a line's end: pasted as usual
        expect(box).to_have_value("see it\nhere")  # the test's paste isn't trusted, so the browser adds nothing
    box.fill("draft **kept**")
    page.keyboard.press("End")
    page.keyboard.press(
        "Control+i"
    )  # adds a pair of stars after the bold run: a change the helps made, kept like typing
    page.keyboard.press("Escape")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    expect(box).to_have_value("draft **kept****")


def test_where_the_browser_cant_edit_as_typing_does_the_helps_still_edit_and_keep_the_draft(
    site: Site, browser: Browser
) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.evaluate("document.execCommand = () => false")  # no insertText in a text box
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    box.click()
    page.keyboard.type("- one")
    page.keyboard.press("Enter")
    page.keyboard.type("two")
    page.keyboard.press("Control+a")
    page.keyboard.press("Control+b")
    expect(box).to_have_value("**- one\n- two**")
    assert page.evaluate("(box => [box.selectionStart, box.selectionEnd])(document.getElementById('lt-text'))") == [
        2,
        13,
    ]
    page.keyboard.press("Escape")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    expect(box).to_have_value("**- one\n- two**")  # each change came as an input event, so the draft kept it


def test_the_bold_italics_and_list_buttons_format_by_touch(site: Site, browser: Browser) -> None:
    page, _ = open_page(
        browser, f"{site.base}{NOTE_URL}", viewport={"width": 375, "height": 700}, has_touch=True, is_mobile=True
    )
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.locator("#lt-text")
    tools = page.get_by_role("toolbar", name="Formatting")
    choose = "([start, end]) => document.getElementById('lt-text').setSelectionRange(start, end)"
    box.fill("make it bold")
    page.evaluate(choose, [8, 12])
    tools.get_by_role("button", name="Bold").tap()
    expect(box).to_have_value("make it **bold**")
    tools.get_by_role("button", name="Italics").tap()  # the box kept its selection: the same word
    expect(box).to_have_value("make it ***bold***")
    tools.get_by_role("button", name="Bold").tap()
    expect(box).to_have_value("make it *bold*")
    assert page.evaluate("document.activeElement.id") == "lt-text"  # and its focus, so typing goes on
    box.fill("one\ntwo\n- three")
    page.evaluate(choose, [0, 9])
    tools.get_by_role("button", name="List").tap()  # lines not yet items become items
    expect(box).to_have_value("- one\n- two\n- three")
    page.evaluate(choose, [3, 3])
    tools.get_by_role("button", name="List").tap()  # all items: plain again, the caret's line only
    expect(box).to_have_value("one\n- two\n- three")
    box.fill("one\n\ntwo")
    page.evaluate(choose, [0, 8])
    tools.get_by_role("button", name="List").tap()  # a blank line between stays blank
    expect(box).to_have_value("- one\n\n- two")
    tools.get_by_role("button", name="List").tap()
    expect(box).to_have_value("one\n\ntwo")
    box.fill("- one\n- two\nthree")
    page.evaluate(choose, [0, 12])  # a selection up to a line's start leaves that line be
    tools.get_by_role("button", name="List").tap()
    expect(box).to_have_value("one\ntwo\nthree")
    box.fill("by keys")
    page.evaluate(choose, [3, 7])
    tools.get_by_role("button", name="Italics").focus()
    page.keyboard.press("Enter")  # from the keyboard too: the box takes the focus back
    expect(box).to_have_value("by *keys*")
    page.keyboard.press("Control+z")  # made in the box, as typing is, so Undo takes it back
    expect(box).to_have_value("by keys")
    box.fill("plain words")
    page.evaluate(choose, [5, 5])
    tools.get_by_role("button", name="List").tap()  # the caret stays by its word
    page.keyboard.type("+")
    expect(box).to_have_value("- plain+ words")
    box.fill("\nafter")
    page.evaluate(choose, [0, 0])
    tools.get_by_role("button", name="List").tap()  # on an empty first line
    page.keyboard.type("x")
    expect(box).to_have_value("- x\nafter")
    box.fill("")
    tools.get_by_role("button", name="List").tap()
    page.keyboard.type("first")
    expect(box).to_have_value("- first")
    for name in ("Bold", "Italics", "List"):
        assert tools.get_by_role("button", name=name).get_attribute("title"), name


def test_a_file_too_large_or_refused_by_the_service_says_why_and_a_dropped_file_is_attached(
    site: Site, browser: Browser
) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    select(page, "GitHub allows")
    page.get_by_role("button", name="Discuss", exact=True).click()
    box = page.get_by_label("Your question")
    error = page.locator(".lt-card .lt-error")
    big = PNG + b"\0" * (5 * 1024 * 1024)
    page.locator(".lt-file-input").set_input_files(files=[{"name": "big.png", "mimeType": "image/png", "buffer": big}])
    expect(error).to_have_text("Not attached: big.png is over 5 MB.")
    page.locator(".lt-file-input").set_input_files(
        files=[{"name": "fake.png", "mimeType": "image/png", "buffer": b"not a picture"}]
    )
    expect(error).to_contain_text("Not attached: the file isn't image/png, as it was sent: send an image")
    assert site.forge.files == {}
    assert page.get_by_role("button", name="Send").is_enabled()  # a refused file doesn't turn threads off
    box.fill("Here:")
    box.evaluate(
        """(box, bytes) => {
          const data = new DataTransfer();
          data.items.add(new File([new Uint8Array(bytes)], "dropped.png", { type: "image/png" }));
          box.dispatchEvent(new DragEvent("drop", { dataTransfer: data, bubbles: true, cancelable: true }));
        }""",
        list(PNG),
    )
    expect(box).to_have_value(f"Here: ![dropped.png](/api/files/{hashlib.sha256(PNG).hexdigest()}.png) ")
    expect(error).to_have_count(0)


def test_nothing_moves_for_a_reader_who_asks_for_reduced_motion(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}", reduced_motion="reduce")
    draw_charts(page)
    assert (
        page.evaluate(
            "[...document.querySelectorAll('.lt-chart-box canvas')].map(c => Chart.getChart(c).options.animation)"
        )
        == [False] * 4
    )
    moving = """[...document.querySelectorAll('body *')].filter(element => {
      const style = getComputedStyle(element);
      return style.animationName !== 'none' || parseFloat(style.transitionDuration) > 0;
    }).length"""
    assert page.evaluate(moving) == 0
    opened = """async d => {
      d.open = true;
      await new Promise(requestAnimationFrame);
      const first = d.getBoundingClientRect().height;
      await new Promise(done => setTimeout(done, 400));
      return first === d.getBoundingClientRect().height;
    }"""
    assert page.locator(".md-typeset details").first.evaluate(opened)  # a foldable section opens at once


def test_without_rough_js_charts_and_islands_are_drawn_plain(site: Site, browser: Browser) -> None:
    page, watched = watched_page(browser, site.base)
    page.route("**/vendor/roughjs/rough.js", lambda route: route.fulfill(body="", content_type="text/javascript"))
    page.goto(f"{site.base}{GALLERY_URL}")
    draw_charts(page)
    assert (
        page.evaluate(
            "[...document.querySelectorAll('.lt-chart-box canvas')].map(c => Chart.getChart(c).config.plugins.length)"
        )
        == [0] * 4
    )
    until(lambda: page.evaluate("document.querySelector('#gallery-merge canvas').width > 0"))
    font = "document.querySelector('#gallery-merge canvas').getContext('2d').font"
    assert "Shantell Sans" in page.evaluate(font)  # its text in the hand font, as when sketched
    assert watched.problems == []


def test_without_the_hand_font_charts_and_diagrams_are_still_drawn(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    page.route("**/shantell-sans/*", lambda route: route.fulfill(status=404, body=""))
    page.goto(f"{site.base}{GALLERY_URL}")
    draw_charts(page)  # in the next font
    page.wait_for_selector("div.mermaid")


def test_an_islands_drawing_is_drawn_again_once_the_hand_font_arrives(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    held: list[Route] = []
    page.route("**/shantell-sans/*", lambda route: held.append(route))
    page.goto(f"{site.base}{GALLERY_URL}", wait_until="domcontentloaded")
    count = """() => {
      const canvas = document.body.appendChild(document.createElement('canvas'));
      window.paints = 0;
      lantern.draw(canvas, () => window.paints++);
    }"""
    until(lambda: page.evaluate("typeof lantern === 'object'"))
    page.evaluate(count)
    page.wait_for_timeout(300)
    before = page.evaluate("paints")
    for route in held:
        route.continue_()
    page.unroute("**/shantell-sans/*")
    until(lambda: page.evaluate("paints") > before)  # drawn again, now in the hand font


def test_charts_are_drawn_as_they_scroll_into_view_without_moving_the_page(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}", viewport={"width": 1280, "height": 600})
    last = page.locator("figure.lt-chart").last
    page.wait_for_load_state("load")
    assert not last.evaluate("f => Chart.getChart(f.querySelector('canvas'))")  # below the fold: not yet
    height = last.evaluate("f => f.getBoundingClientRect().height")
    last.scroll_into_view_if_needed()
    until(lambda: last.evaluate("f => Chart.getChart(f.querySelector('canvas')) !== undefined"))
    assert last.evaluate("f => f.getBoundingClientRect().height") == height  # its room was kept for it
    hover = "f => Chart.getChart(f.querySelector('canvas')).tooltip.options.animation.duration"
    assert last.evaluate(hover) == 150  # the tooltip follows the pointer at the kit's --lt-quick, as every hover


@pytest.mark.parametrize("url", ["/orbit/", NOTE_URL])
def test_a_page_rises_in_title_first_then_its_summary_then_the_rest(site: Site, browser: Browser, url: str) -> None:
    page, _ = open_page(browser, f"{site.base}{url}")
    delays = """() => ['h1', '.lt-summary', '.lt-summary + *', '[data-lantern-note]'].map(selector => {
      const element = document.querySelector(`.md-content__inner ${selector}`);
      return element && [getComputedStyle(element).animationName, getComputedStyle(element).animationDelay];
    })"""
    title, summary, rest, wrapper = page.evaluate(delays)
    assert (title, summary, rest) == (["lt-rise", "0s"], ["lt-rise", "0.04s"], ["lt-rise", "0.08s"])
    assert wrapper in (None, ["none", "0s"])  # a note's wrapper stays still, so its blocks don't fade twice


def test_every_block_sits_the_same_close_distance_under_its_heading(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    settled(page)  # the page has risen in
    gaps = """() => Object.fromEntries([...document.querySelectorAll('.md-content :is(h2, h3)')].map(heading => {
      const next = heading.nextElementSibling;
      const gap = next.getBoundingClientRect().top - heading.getBoundingClientRect().bottom;
      return [next.tagName + '.' + next.classList[0], gap];
    }))"""
    measured = page.evaluate(gaps)
    assert {"DIV.mermaid", "DETAILS.undefined", "DIV.highlight", "P.undefined"} <= measured.keys()
    assert max(measured.values()) - min(measured.values()) < 1, measured


@pytest.mark.parametrize(
    ("url", "first", "then"), [(GALLERY_URL, "text", "callouts"), (NOTE_URL, "why-limits-exist", "backing-off")]
)
def test_a_linked_heading_glows_and_doesnt_fade_in_again_once_another_is(
    site: Site, browser: Browser, url: str, first: str, then: str
) -> None:
    page, _ = open_page(browser, f"{site.base}{url}")
    settled(page)  # the page has risen in
    fades = """async ([first, then]) => {
      location.hash = '#' + first;
      await new Promise(done => setTimeout(done, 300));
      const heading = document.getElementById(first);
      const seen = [getComputedStyle(heading).animationName];
      location.hash = '#' + then;
      for (let i = 0; i < 10; i++) {
        await new Promise(requestAnimationFrame);
        seen.push(getComputedStyle(heading).opacity);
      }
      return seen;
    }"""
    glowing, *opacities = page.evaluate(fades, [first, then])
    assert "lt-target" in glowing  # the linked heading glows
    assert set(opacities) == {"1"}  # and doesn't fade in again once another is linked


def test_diagrams_are_drawn_by_hand_in_the_kits_colours(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    page.wait_for_selector("div.mermaid")
    config = "(({ look, fontFamily }) => [look, fontFamily])(mermaid.mermaidAPI.getConfig())"
    assert page.evaluate(config) == ["handDrawn", '"Shantell Sans", cursive']
    svg = page.evaluate("mermaid.render('probe', 'graph LR\\n a --> b').then(drawn => drawn.svg)")
    assert "var(--md-mermaid-node-bg-color)" in svg  # the theme's colours, so it follows light and dark
    assert "min-width:" in svg  # wide diagrams scroll rather than shrink
    assert watched.problems == []


@pytest.mark.parametrize("scale", [1, 1.1, 2.2])  # 1.1 and 2.2: a screen zoomed to 110%, plain and Retina
def test_a_long_label_wraps_inside_its_box_at_any_zoom(site: Site, playwright: Playwright, scale: float) -> None:
    # the browser's own scale, as zooming sets it; emulating one (a context's device_scale_factor) doesn't
    # round lengths the way zoom does
    zoomed = playwright.chromium.launch(args=[f"--force-device-scale-factor={scale}"])
    try:
        page, watched = open_page(zoomed, f"{site.base}{GALLERY_URL}")
        page.wait_for_selector("div.mermaid")
        source = 'graph LR\n a["A label long enough that it has to wrap onto several lines"] --> b[Short]'
        svg = page.evaluate("source => mermaid.render('probe', source).then(drawn => drawn.svg)", source)
    finally:
        zoomed.close()
    wrapped = re.findall(r'<div [^>]*style="([^"]*)"><span[^>]*>(?:<p>)?A label long', svg)
    assert len(wrapped) == 1
    assert "white-space: break-spaces" in wrapped[0]
    assert watched.problems == []


def test_lengths_measured_outside_a_drawing_are_left_as_they_are(site: Site, browser: Browser) -> None:
    # 33.33 px is no whole number of 1/64 px, so rounding would show; measured before and after a
    # drawing that fails
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    page.wait_for_selector("div.mermaid")
    widths = page.evaluate(
        """async () => {
            const probe = document.body.appendChild(document.createElement("div"));
            probe.style.cssText = "width: 100px; transform: scale(0.3333); transform-origin: 0 0";
            const before = probe.getBoundingClientRect().width;
            await mermaid.render("broken", "graph LR\\n a[").catch(() => {});
            return [before, probe.getBoundingClientRect().width];
        }"""
    )
    assert widths == [pytest.approx(33.33, abs=1e-4)] * 2
    assert watched.problems == []


DIAGRAMS = {
    "flowchart": "graph LR\n subgraph G[A group]\n a[One] --> b{Two}\n end\n b -->|yes| c",
    "sequence": "sequenceDiagram\n A->>B: hi\n Note over B: a note\n B-->>A: back",
    "class": 'classDiagram\n A <|-- B\n A : +int x\n note for A "a note"',
    "state": "stateDiagram-v2\n [*] --> A\n state A {\n [*] --> B\n }\n A --> C\n note right of C : a note",
    "entities": "erDiagram\n CUSTOMER ||--o{ ORDER : places\n CUSTOMER {\n string name\n int id\n }",
    "gantt": "gantt\n dateFormat YYYY-MM-DD\n section One\n a :done, a1, 2026-01-01, 3d\n b :active, b1, after a1, 3d"
    "\n section Two\n c :crit, c1, after b1, 2d\n d : d1, after c1, 2d",
    "pie": 'pie title Pets\n "Dogs" : 40\n "Cats" : 30\n "Rats" : 20',
    "mindmap": "mindmap\n root((Root))\n  One\n   A\n  Two\n  Three",
    "timeline": "timeline\n title History\n 2024 : One\n 2025 : Two : Three\n 2026 : Four",
    "git": 'gitGraph\n commit\n branch dev\n commit\n checkout main\n commit tag: "v1"\n merge dev',
    "quadrant": "quadrantChart\n title Reach\n x-axis Low --> High\n y-axis Low --> High"
    "\n A: [0.3, 0.6]\n B: [0.7, 0.2]",
    "journey": "journey\n title A day\n section Morning\n  Wake: 3: Me\n  Tea: 5: Me, You"
    "\n section Evening\n  Read: 4: You",
    "xy": "xychart-beta\n title Sales\n x-axis [a, b, c]\n y-axis 0 --> 10\n bar [3, 7, 5]\n line [2, 6, 8]",
    "requirement": "requirementDiagram\n requirement r {\n id: 1\n text: a need\n }\n element e {\n type: x\n }"
    "\n e - satisfies -> r",
}


@pytest.mark.parametrize("scheme", ["default", "slate"])
@pytest.mark.parametrize("kind", DIAGRAMS)
def test_every_kind_of_diagram_is_drawn_in_the_kits_colours(
    site: Site, browser: Browser, kind: str, scheme: str
) -> None:
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    page.wait_for_selector("div.mermaid")
    page.evaluate("scheme => document.body.setAttribute('data-md-color-scheme', scheme)", scheme)
    foreign = """async source => {
      const { svg } = await mermaid.render('probe', source);
      const host = Object.assign(document.createElement('div'), { className: 'mermaid', innerHTML: svg });
      document.querySelector('article.md-typeset').append(host);
      const kit = ['--md-mermaid-node-bg-color', '--md-mermaid-node-fg-color', '--md-mermaid-edge-color',
        '--md-mermaid-label-fg-color', '--md-mermaid-label-bg-color', '--lt-wash-strong', '--lt-warning',
        '--lt-warning-background', '--lt-on-accent', '--lt-text', '--lt-muted', '--lt-faint', '--lt-background',
        ...[1, 2, 3, 4, 5, 6].map(n => `--lt-series-${n}`)].map(name => {
        const probe = host.appendChild(document.createElement('i'));
        probe.style.color = `var(${name})`;
        return getComputedStyle(probe).color;
      });
      const allowed = new Set([...kit, 'none', 'rgba(0, 0, 0, 0)']);
      return [...new Set([...host.querySelectorAll('svg *')].flatMap(element => {
        const style = getComputedStyle(element);
        return [style.fill, style.stroke, style.color].filter(colour => !allowed.has(colour))
          .map(colour => `${element.tagName}.${element.getAttribute('class')}: ${colour}`);
      }))];
    }"""
    assert page.evaluate(foreign, DIAGRAMS[kind]) == []  # no colour of Mermaid's own, nor a marker
    assert watched.problems == []


def test_the_island_api_names_what_it_cant_find_and_gives_drawings_a_name(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{GALLERY_URL}")
    page.get_by_role("group", name="Parts merging pairwise").wait_for()
    refused = "id => { try { lantern.island(id); return null } catch (error) { return error.message } }"
    assert page.evaluate(refused, "typo") == 'lantern.island: no island has the id "typo"'
    page.evaluate("document.body.append(Object.assign(document.createElement('div'), { id: 'plain' }))")
    assert page.evaluate(refused, "plain") == 'lantern.island: no island has the id "plain"'
    canvas = page.locator("#gallery-merge canvas")
    assert (canvas.get_attribute("role"), canvas.get_attribute("aria-label")) == ("img", "Parts merging pairwise")


def test_islands_are_sketched_unless_turned_off_or_too_busy(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}{GALLERY_URL}")
    page.get_by_role("group", name="Parts merging pairwise").wait_for()
    sketch = """(id, shapes, attributes = {}) => {
      const element = Object.assign(document.createElement('div'), { id, className: 'lt-island' });
      for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
      element.append(Object.assign(document.createElement('canvas'), { className: 'lt-canvas' }));
      document.querySelector('#gallery-merge').after(element);
      element.ltDrawn = [];
      lantern.draw(element.querySelector('canvas'), (ctx, { width, colors }) => {
        element.ltDrawn.push(ctx === ctx.canvas.getContext('2d') ? 'plain' : 'sketched');
        ctx.fillStyle = colors.series[0];
        for (let i = 0; i < shapes; i++) ctx.fillRect((i * 7) % width, 10 + 7 * Math.floor((i * 7) / width), 5, 5);
        ctx.beginPath(); ctx.moveTo(0, 0); ctx.quadraticCurveTo(40, 80, 80, 0); ctx.stroke();
      });
    }"""
    drawn = "id => document.getElementById(id).ltDrawn"
    page.evaluate(f"({sketch})('few', 10)")
    page.evaluate(f"({sketch})('busy', 400)")
    page.evaluate(f"({sketch})('off', 10, {{'data-sketch': 'off'}})")
    # A drawing may be redrawn (a resize, the fonts arriving); what matters is how each was made.
    until(lambda: page.evaluate(drawn, "busy")[-1:] == ["plain"])  # past the limit, drawn again plain
    assert page.evaluate(drawn, "busy")[0] == "sketched"
    assert set(page.evaluate(drawn, "few")) == {"sketched"}
    assert set(page.evaluate(drawn, "off")) == {"plain"}
    assert watched.problems == []


def test_a_page_without_diagrams_maths_or_charts_loads_none_of_their_libraries(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}/")
    assert vendored(page) == []
    assert any(src.endswith("lantern/kit/lantern.js") for src in page.evaluate("[...document.scripts].map(s => s.src)"))


def test_a_page_with_only_a_chart_loads_only_chart_js_and_rough_js(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    assert vendored(page) == ["chart.js/chart.umd.min.js", "roughjs/rough.js"]


def test_pages_are_served_with_the_services_policy(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    response = page.goto(f"{site.base}{GALLERY_URL}")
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
    card = page.get_by_role("complementary", name="Threads")
    card.get_by_role("heading", name="About an earlier version").wait_for()
    items = card.locator(".lt-thread-link").all_text_contents()  # as written: the label is drawn in capitals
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


# ── the card's states ───────────────────────────────────────────────────────


def test_no_threads_yet_says_how_to_start_one(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").click()
    page.get_by_role("complementary", name="Threads").get_by_text("No threads on this page yet").wait_for()
    assert page.evaluate("document.activeElement.id") == "lt-card-title"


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
    card = page.get_by_role("complementary", name="Threads")
    assert card.locator(".lt-message-body strong").inner_text() == "zero"
    assert card.locator(".lt-message-head time").get_attribute("title")
    card.get_by_label("Reply").fill("Because the window starts again.")
    card.get_by_role("button", name="Send").click()
    page.get_by_role("status").filter(has_text="Reply sent.").wait_for(state="attached")
    assert site.forge.stored[number].messages[-1].body == "Because the window starts again."
    card.get_by_role("button", name="Done").click()
    page.get_by_role("status").filter(has_text="Thread closed.").wait_for(state="attached")
    assert site.forge.stored[number].closure is not None
    card.get_by_text("Closed (done). Writing again reopens it.").wait_for()
    mark = page.locator("mark.lt-mark")
    assert "lt-closed" in (mark.get_attribute("class") or "")
    card.get_by_label("Reply").fill("One more thing.")
    card.get_by_role("button", name="Send").click()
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
    card = page.get_by_role("complementary", name="Threads")
    summaries = card.locator(".lt-thread-link .lt-muted")
    summaries.first.wait_for()
    assert summaries.all_text_contents()[:2] == [f"#{waiting} · open · 0 replies", f"#{answered} · your turn · 1 reply"]
    closed = card.locator("details")
    assert closed.locator("summary").inner_text() == "Closed (3)"
    assert closed.get_attribute("open") is None  # collapsed
    closed.locator("summary").click()
    assert [text.split(" · ")[1] for text in summaries.all_text_contents()[2:]] == [
        "done",
        "updated in 0123456",
        "resolved: As meant",
    ]
    summaries.nth(3).click()
    card.get_by_text("Closed (updated in 0123456). Writing again reopens it.").wait_for()


def test_a_failed_done_says_so_and_leaves_the_thread_open(site: Site, browser: Browser) -> None:
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    page.route(f"**/api/threads/{number}/close", lambda route: route.abort(), times=1)
    card = page.get_by_role("complementary", name="Threads")
    card.get_by_role("button", name="Done").click()
    alert = card.get_by_role("alert")
    alert.wait_for()
    assert alert.inner_text() == "You're offline, or the site can't be reached. Try again when you can."
    assert site.forge.stored[number].closure is None
    card.get_by_role("button", name="Done").click()
    card.get_by_text("Closed (done). Writing again reopens it.").wait_for()


def test_done_refused_as_unavailable_turns_writing_off_in_the_thread(site: Site, browser: Browser) -> None:
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    body = json.dumps({"error": "GitHub can't be reached"})
    page.route(f"**/api/threads/{number}/close", lambda route: route.fulfill(status=503, body=body), times=1)
    card = page.get_by_role("complementary", name="Threads")
    card.get_by_role("button", name="Done").click()
    alert = card.locator(".lt-error[role=alert]")
    alert.wait_for()
    assert alert.inner_text() == "Threads are unavailable: GitHub can't be reached."
    assert card.get_by_role("button", name="Done").is_disabled()
    assert card.get_by_role("button", name="Send").is_disabled()
    assert site.forge.stored[number].closure is None


def test_the_threads_button_opens_and_closes_the_card_and_focus_follows(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    toggle = page.get_by_role("button", name="Threads (0)")
    card = page.get_by_role("complementary", name="Threads")
    toggle.click()
    card.wait_for()
    assert toggle.get_attribute("aria-expanded") == "true"
    assert page.evaluate("document.activeElement.id") == "lt-card-title"
    toggle.click()
    card.wait_for(state="hidden")
    assert toggle.get_attribute("aria-expanded") == "false"
    assert page.evaluate("document.activeElement.textContent") == "Threads (0)"
    toggle.click()
    card.get_by_role("button", name="Close").click()
    card.wait_for(state="hidden")
    assert page.evaluate("document.activeElement.textContent") == "Threads (0)"


def _no_threads(site: Site) -> str:
    return "No threads on this page yet"


def _only_earlier_threads(site: Site) -> str:
    stored(site, "a sentence since rewritten", heading="Backing off")
    return "About an earlier version"


def _only_closed_threads(site: Site) -> str:
    number = stored(site, "GitHub allows", suffix="a fixed number of calls")
    site.forge.stored[number] = replace(site.forge.stored[number], closure=Closure("done"))
    return "Closed (1)"


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(_no_threads, id="no-threads"),
        pytest.param(_only_earlier_threads, id="earlier-version-heading"),
        pytest.param(_only_closed_threads, id="closed-summary"),
    ],
)
def test_over_the_list_close_sits_level_with_its_first_line_and_clear_of_it(
    site: Site, browser: Browser, shape: Callable[[Site], str]
) -> None:
    """Whatever the list starts with (a line, a heading, the closed threads' summary); a thread: the card test."""
    text = shape(site)
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    page.locator(".lt-toolbar .lt-button", has_text="Threads").click()
    card = page.get_by_role("complementary", name="Threads")
    line = card.get_by_text(text)
    line.wait_for()
    settled(page)
    close = card.get_by_role("button", name="Close").bounding_box()
    first = line.bounding_box()
    assert close is not None
    assert first is not None
    assert first_line_middle(line) == pytest.approx(close["y"] + close["height"] / 2, abs=2)
    assert first["x"] + first["width"] <= close["x"]
    summary = card.locator("summary")
    if summary.count():
        summary.click()  # the closed threads, shown: the card grows upwards
        close = card.get_by_role("button", name="Close").bounding_box()
        assert close is not None
    full = card.locator(".lt-card-body").evaluate(
        "body => body.getBoundingClientRect().right - parseFloat(getComputedStyle(body).paddingRight)"
    )
    for link in card.locator(".lt-thread-link").all():
        box = link.bounding_box()
        assert box is not None
        right = box["x"] + box["width"]
        if box["y"] < close["y"] + close["height"]:  # beside Close: clear of it
            assert right <= close["x"]
        else:  # below it: the card's full width
            assert right == pytest.approx(full, abs=1)


def test_threads_that_fail_to_load_offer_to_try_again(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    page.route("**/api/threads?*", lambda route: route.abort(), times=1)
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").click()
    card = page.get_by_role("complementary", name="Threads")
    card.get_by_text("Threads couldn't be loaded: You're offline, or the site can't be reached.").wait_for()
    card.get_by_role("button", name="Try again").click()
    card.get_by_text("No threads on this page yet").wait_for()


def test_a_thread_started_before_a_retried_load_is_marked_once(site: Site, browser: Browser) -> None:
    page, _ = watched_page(browser, site.base)
    page.route("**/api/threads?*", lambda route: route.abort(), times=1)
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    select(page, REPEATED, 1)
    start_thread(page, "Before the retry")
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    page.get_by_role("button", name="All threads").click()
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
    card = page.get_by_role("complementary", name="Threads")
    alert = card.locator(".lt-error[role=alert]")
    alert.wait_for()
    assert alert.inner_text() == says
    assert page.get_by_label("Your question").input_value() == "Refused?"
    assert card.get_by_role("button", name="Retry").is_disabled() == turned_off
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
    card = page.get_by_role("complementary", name="Threads")
    assert card.is_hidden()
    page.locator("mark.lt-mark").focus()
    page.keyboard.press("Enter")
    card.get_by_role("heading", name="#1").wait_for()


def test_message_times_say_how_long_ago(site: Site, browser: Browser) -> None:
    now = datetime.now(UTC)
    ages = [timedelta(seconds=30), timedelta(minutes=59, seconds=30), timedelta(days=2), timedelta(days=400)]
    number = stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    thread = site.forge.stored[number]
    site.forge.stored[number] = replace(thread, messages=tuple(Message(READER, "Hm", now - age) for age in ages))
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}")
    page.locator("mark.lt-mark").click()
    times = page.locator(".lt-message-head time").all_text_contents()  # as written: the label is drawn in capitals
    assert times == ["just now", "59 minutes ago", "2 days ago", "last year"]


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 800}, {"width": 375, "height": 700}])
def test_discuss_stays_in_reach_with_the_card_open(site: Site, browser: Browser, viewport: dict[str, int]) -> None:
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
    box = page.get_by_label("Your question")
    assert not box.is_editable()  # typing now would be lost with the sent draft
    box.focus()
    page.evaluate("document.getElementById('lt-text').setSelectionRange(0, 4)")
    for key in ("Control+b", "Tab", "Enter"):
        page.keyboard.press(key)  # nor do the writing helps change it
    box.focus()
    page.evaluate(
        """() => {
          const box = document.getElementById("lt-text");
          box.setSelectionRange(0, 4);
          const data = new DataTransfer();
          data.setData("text/plain", "https://example.com/");
          box.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
        }"""
    )
    expect(box).to_have_value("Sent once")
    for name in ("Bold", "Italics", "List"):
        expect(page.get_by_role("toolbar", name="Formatting").get_by_role("button", name=name)).to_be_disabled()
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
    assert page.locator(".lt-card blockquote").inner_text().startswith("When the limit is reached")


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
    retry = page.get_by_role("button", name="Retry")
    expect(retry).to_have_text("")  # a symbol, as Send is
    expect(retry.locator("svg path")).to_have_attribute("d", re.compile(r"^[Mm]"))
    retry.click()
    page.get_by_role("status").filter(has_text="Thread started.").wait_for(state="attached")
    assert site.forge.stored[1].messages[0].body == "Will this arrive?"
    assert page.evaluate(focused) == "lt-card-title"
    page.get_by_role("button", name="Close").click()
    assert page.locator("mark.lt-active").count() == 0
    page.locator("mark.lt-mark").first.click()
    expect(page.locator("mark.lt-active")).not_to_have_count(0)  # the thread shown is lit again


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


def test_phone_width_puts_the_card_over_the_bottom_of_the_page(site: Site, browser: Browser) -> None:
    page, _ = open_page(
        browser,
        f"{site.base}{NOTE_URL}",
        viewport={"width": 375, "height": 700},
        has_touch=True,
        reduced_motion="reduce",
    )  # where it rests, not where it rises from
    page.get_by_role("button", name="Threads (0)").click()
    box = page.get_by_role("complementary", name="Threads").bounding_box()
    assert box is not None
    assert box["width"] == 375
    assert box["y"] + box["height"] == 700
    assert page.evaluate("document.documentElement.scrollWidth") <= 375


@pytest.mark.parametrize("width", [375, 400, 768])
def test_no_page_is_wider_than_a_phone_or_tablet_screen(site: Site, browser: Browser, width: int) -> None:
    for url in ("/", GALLERY_URL, NOTE_URL):
        page, _ = open_page(browser, f"{site.base}{url}", viewport={"width": width, "height": 800})
        if url == GALLERY_URL:
            draw_charts(page)
        assert page.evaluate("document.documentElement.scrollWidth") <= width, url


def test_the_rail_lists_the_projects_and_the_header_holds_search_and_the_toggle(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}{NOTE_URL}", viewport={"width": 1280, "height": 800})
    rail = page.locator(".md-sidebar--primary")
    assert rail.get_by_role("link", name="Orbit").is_visible()
    assert rail.get_by_role("link", name="Tags").is_visible()
    assert rail.locator("a.md-nav__link--active", has_text="Rate limits").is_visible()  # the project is open
    icons = """() => [...document.querySelectorAll('.md-sidebar--primary [data-md-level="0"] > ul > li')].map(item => {
      const link = item.querySelector(':scope > a, :scope > .md-nav__container > a');
      const mask = getComputedStyle(link, '::before').maskImage;
      const name = mask.includes('M15 21') ? 'home' : mask.includes('circle') ? 'tag'
        : mask.includes('m6 14') ? 'open' : 'folder';
      return [link.textContent.trim(), name];
    })"""
    assert page.evaluate(icons) == [["Home", "home"], ["Orbit", "open"], ["Tags", "tag"]]
    page.goto(f"{site.base}/tags/")
    assert page.evaluate(icons)[-1] == ["Tags", "tag"]  # on its own page too, where its link is "././"
    page.goto(f"{site.base}{NOTE_URL}")
    hovered = rail.get_by_role("link", name="Tags")
    hovered.hover()
    wash = "a => { const probe = a.appendChild(document.createElement('i')); probe.style.background = 'var(--lt-wash)';"
    wash += " const color = getComputedStyle(probe).backgroundColor; probe.remove(); return color; }"
    expect(hovered).to_have_css("background-color", hovered.evaluate(wash))  # the kit's hover, not the theme's
    curves = """() => {
      const item = document.querySelector('.md-sidebar--primary .md-nav__item--nested:has(> .md-nav__toggle)');
      const chevron = getComputedStyle(item.querySelector('.md-nav__icon'), '::after').transitionTimingFunction;
      return [chevron, getComputedStyle(item.querySelector(':scope > nav')).transitionTimingFunction];
    }"""
    chevron, folding = page.evaluate(curves)
    assert folding.startswith(chevron)  # a project's list folds on the curve its chevron turns on
    search = page.locator(".md-header .md-search__button").bounding_box()
    toggle = page.locator(".md-header [data-md-component=palette]").bounding_box()
    assert search is not None
    assert toggle is not None
    assert abs(search["x"] + search["width"] / 2 - 640) < 60  # in the middle of the bar
    assert toggle["x"] > 1180  # at its right end
    assert page.locator(".md-header__title").count() == 0  # the logo stands for the site's name
    button = page.locator(".md-header [data-md-component=palette] .md-header__button:visible").first
    button.hover()
    expect(button).to_have_css("opacity", "1")  # it brightens like search, not the theme's fade
    paces = "b => [b, document.querySelector('.md-search__button')].map(e => getComputedStyle(e).transitionDuration)"
    assert len(set(button.evaluate(paces)[0].split(", ") + button.evaluate(paces)[1].split(", "))) == 1
    loaded = "font => document.fonts.load(`16px ${font}`).then(faces => faces.length)"
    for font in ('"Schibsted Grotesk"', '"Geist Mono"', '"Shantell Sans"'):
        assert page.evaluate(loaded, font) == 1, font  # the kit's own copy, from the site


SHARE_SHEET = """
navigator.canShare = () => TAKES_FILES;
navigator.share = async ({files}) => {
  if ("FAILS") throw new DOMException("the sheet failed", "FAILS");
  document.body.dataset.sharedText = await files[0].text();
  document.body.dataset.shared = files[0].name;
};
"""
"""A share sheet, in place of the device's: it takes files when TAKES_FILES is true, and fails with the
DOMException named FAILS, unless FAILS is empty."""


def share_link(site: Site, browser: Browser, *, takes_files: bool, fails: str = "") -> tuple[Page, Locator, Watched]:
    """A note's page with a share sheet in place of the device's, and its Share link, its file fetched."""
    page, watched = watched_page(browser, site.base, accept_downloads=True, reduced_motion="reduce")
    page.add_init_script(SHARE_SHEET.replace("TAKES_FILES", str(takes_files).lower()).replace("FAILS", fails))
    page.goto(f"{site.base}{NOTE_URL}")
    link = page.get_by_role("link", name="Share")
    with page.expect_response(lambda response: response.url.endswith("/note.md")):
        link.hover()  # the file is fetched as the reader reaches for the link
    return page, link, watched


def test_share_gives_the_note_as_a_markdown_file(site: Site, browser: Browser) -> None:
    # with motion: the blocks' rise puts the title on a layer of its own, which would take Share's clicks
    page, watched = open_page(browser, f"{site.base}{NOTE_URL}", accept_downloads=True)
    with page.expect_download() as download:
        page.get_by_role("link", name="Share").click()
    assert download.value.suggested_filename == "limits.md"
    text = Path(download.value.path()).read_text(encoding="utf-8")
    assert text.startswith("# Rate limits\n\nWhat it is.\n\n## Why limits exist\n")
    assert "**Calls per hour**\n\n| x | calls |\n" in text
    assert "*Interactive: A demo island (open the note on its site to use it).*" in text
    assert watched.problems == []


def test_share_hands_the_file_to_a_share_sheet_that_takes_files(site: Site, browser: Browser) -> None:
    page, link, watched = share_link(site, browser, takes_files=True)
    downloads: list[str] = []
    page.on("download", lambda download: downloads.append(download.suggested_filename))
    link.click()
    expect(page.locator("body")).to_have_attribute("data-shared", "limits.md")
    assert page.evaluate("document.body.dataset.sharedText").startswith("# Rate limits\n")
    assert downloads == []
    assert watched.problems == []


@pytest.mark.parametrize(
    ("takes_files", "fails"),
    [(False, ""), (True, "NotAllowedError")],
    ids=["refuses files", "fails"],
)
def test_share_downloads_the_file_where_the_share_sheet_wont_take_it(
    site: Site, browser: Browser, takes_files: bool, fails: str
) -> None:
    page, link, watched = share_link(site, browser, takes_files=takes_files, fails=fails)
    with page.expect_download() as download:
        link.click()
    assert download.value.suggested_filename == "limits.md"
    assert page.locator("body").get_attribute("data-shared") is None
    assert watched.problems == []


def fetch_fails(route: Route) -> None:
    """Answer a script's fetch with a server error, and let anything else through."""
    if route.request.resource_type == "fetch":
        route.fulfill(status=500)
    else:
        route.continue_()


def test_share_downloads_the_file_when_it_couldnt_be_fetched_first(site: Site, browser: Browser) -> None:
    page, watched = watched_page(browser, site.base, accept_downloads=True, reduced_motion="reduce")
    page.add_init_script(SHARE_SHEET.replace("TAKES_FILES", "true").replace("FAILS", ""))
    page.goto(f"{site.base}{NOTE_URL}")
    page.route("**/note.md", fetch_fails)
    link = page.get_by_role("link", name="Share")
    with page.expect_response(lambda response: response.url.endswith("/note.md")):
        link.hover()
    with page.expect_download() as download:
        link.click()
    assert download.value.suggested_filename == "limits.md"
    assert [problem for problem in watched.problems if "status of 500" not in problem] == []


def test_a_second_click_while_the_sheet_is_open_does_nothing_more(site: Site, browser: Browser) -> None:
    page, link, watched = share_link(site, browser, takes_files=True)
    page.evaluate(
        """() => {  // a sheet that stays open, and refuses a second share meanwhile, as a device's does
          let open = false;
          navigator.share = () => {
            if (open) return Promise.reject(new DOMException("a share is open", "InvalidStateError"));
            open = true;
            document.body.dataset.shared = "open";
            return new Promise(() => {});
          };
        }"""
    )
    downloads: list[str] = []
    page.on("download", lambda download: downloads.append(download.suggested_filename))
    link.click()
    expect(page.locator("body")).to_have_attribute("data-shared", "open")
    link.click()
    page.evaluate("new Promise(resolve => setTimeout(resolve, 200))")
    assert downloads == []
    assert watched.problems == []


def test_closing_the_share_sheet_does_nothing_more(site: Site, browser: Browser) -> None:
    page, link, watched = share_link(site, browser, takes_files=True, fails="AbortError")
    downloads: list[str] = []
    page.on("download", lambda download: downloads.append(download.suggested_filename))
    link.click()
    link.focus()  # a round trip to the page, after the sheet's answer
    page.evaluate("new Promise(resolve => setTimeout(resolve, 200))")
    assert downloads == []
    assert watched.problems == []


# ── the home page ────────────────────────────────────────────────────────────

PROJECTS = [f"Project {letter}" for letter in "ABCDEFGHIJKL"]
"""Twelve projects: A has 1 page, B 2, C 3, D 4, and E starts again at 1; L was updated most recently, A longest ago."""
HOME_NOW = datetime(2026, 3, 9, 17, tzinfo=UTC)
"""The home page tests' time: 1 pm in New York, the day after its clocks went forward an hour."""
HOME_ZONE = "America/New_York"
AGES = {"Project L": [0, 1, 6, 7], "Project K": [30, 31, 40], "Project J": [41, 42], "Project I": [43]}
"""How many days before HOME_NOW the ten newest pages were updated, each project's in page order."""


@pytest.fixture(scope="module")
def many(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A data folder whose site has more projects than the home page shows at once."""
    top = tmp_path_factory.mktemp("many")
    files: dict[str, str | bytes] = {}
    updated: dict[PurePosixPath, datetime] = {}
    for number, title in enumerate(PROJECTS):
        name = f"project-{title[-1].lower()}"
        summary = "Gears and pulleys." if title == "Project C" else f"{title} notes."
        files[f"{name}/.lantern.json"] = json.dumps(
            {"project_id": f"P0000000{number:02d}", "title": title, "summary": summary}
        )
        for page in range(number % 4 + 1):
            path = f"{name}/page-{page}.md"
            files[path] = note(note_id=f"01JF3K8V{number:02d}", title=f"{title} page {page}").replace(
                f"id: 01JF3K8V{number:02d}", f"id: 01JF3K{page}V{number:02d}"
            )
            age = AGES[title][page] if title in AGES else 100 - 3 * number
            updated[PurePosixPath(path)] = HOME_NOW - timedelta(days=age, seconds=page)
    space = write(top / "space", files)
    tree = folder_tree(space)
    assert errors(check(tree, tree.paths(), load_manifest())) == []
    model = build_model(space, updated)
    folder = top / "data" / build_loop.BUILDS_DIR / "b1"
    render(model, folder / build_loop.RENDER_DIR, island_class=load_manifest().island_class)
    write_note_index(model, folder / build_loop.NOTE_INDEX)
    (folder / build_loop.BUILD_FILE).write_text(json.dumps({"commit": "c" * 40, "built_at": UPDATED.isoformat()}))
    (top / "data" / build_loop.CURRENT).symlink_to(Path(build_loop.BUILDS_DIR, "b1"), target_is_directory=True)
    return top / "data"


def project_names(page: Page) -> list[str]:
    """The projects the home page shows, in order."""
    return page.locator(".lt-projects > li:not([hidden]) > a").all_inner_texts()


def test_a_long_projects_list_shows_the_latest_first_and_the_rest_on_asking(many: Path, browser: Browser) -> None:
    for site in serving(many, with_threads=False):
        page, watched = open_page(browser, f"{site.base}/", reduced_motion="reduce")
        assert project_names(page) == PROJECTS[::-1][:8]  # recently updated first
        page.get_by_role("button", name="Show all 12 projects").click()
        assert project_names(page) == PROJECTS[::-1]
        page.get_by_role("button", name="Show fewer").click()
        assert len(project_names(page)) == 8
        page.get_by_label("Sort projects").select_option("Name")
        assert project_names(page) == PROJECTS[:8]
        page.get_by_label("Sort projects").select_option("Most pages")
        assert project_names(page)[:3] == ["Project D", "Project H", "Project L"]  # 4 pages each, then by name
        page.reload()
        assert page.get_by_label("Sort projects").input_value() == "pages"  # remembered on the device
        assert watched.problems == []
        for scheme in ("default", "slate"):
            page.evaluate(f"document.body.setAttribute('data-md-color-scheme', '{scheme}')")
            violations = Axe().run(page, context={"include": [[".md-content"]]}).response["violations"]
            assert [violation["id"] for violation in violations] == []


def test_the_filter_finds_projects_by_name_or_description_and_says_how_many(many: Path, browser: Browser) -> None:
    for site in serving(many, with_threads=False):
        page, _ = open_page(browser, f"{site.base}/")
        filter_box = page.get_by_label("Filter projects")
        filter_box.fill("pulleys")
        assert project_names(page) == ["Project C"]
        page.get_by_role("status").filter(has_text="1 of 12 projects match.").wait_for()
        assert page.get_by_role("button", name="Show all 12 projects").is_hidden()
        filter_box.fill("project")
        assert len(project_names(page)) == 12  # every match, not the first eight
        filter_box.fill("page")  # every row's page count says it, but no name or description
        page.get_by_text("No project matches “page”.").wait_for()
        filter_box.fill("nothing like it")
        page.get_by_text("No project matches “nothing like it”.").wait_for()
        filter_box.press("Escape")
        assert len(project_names(page)) == 8


def test_each_section_folds_under_its_heading_and_stays_folded(many: Path, browser: Browser) -> None:
    for site in serving(many, with_threads=False):
        page, _ = open_page(browser, f"{site.base}/")
        fold = page.get_by_role("button", name="Projects", exact=True)
        assert fold.get_attribute("aria-expanded") == "true"
        fold.click()
        assert fold.get_attribute("aria-expanded") == "false"
        assert page.locator(".lt-projects").is_hidden()
        assert page.get_by_role("link", name="Project L page 0").is_visible()  # the other section stays open
        page.reload()
        assert page.locator(".lt-projects").is_hidden()
        page.get_by_role("button", name="Projects", exact=True).click()
        assert page.locator(".lt-projects").is_visible()


def test_recent_pages_are_grouped_by_calendar_day_in_the_readers_zone(many: Path, browser: Browser) -> None:
    for site in serving(many, with_threads=False):
        page, _ = watched_page(browser, site.base, timezone_id=HOME_ZONE)
        page.clock.set_fixed_time(HOME_NOW)
        page.goto(f"{site.base}/")
        page.locator("h3.lt-group").first.wait_for()
        groups = page.evaluate(
            """() => [...document.querySelectorAll("h3.lt-group")].map(heading =>
                [heading.textContent, heading.nextElementSibling.querySelectorAll(":scope > li").length])"""
        )
        # days before: 0 | 1, though 23 hours from midnight to midnight | 6 | 7 and 30 | 31 and over
        assert groups == [["Today", 1], ["Yesterday", 1], ["This week", 1], ["This month", 2], ["Earlier", 5]]


@pytest.mark.parametrize("sort", ["bogus", "constructor"])  # "constructor": every object has one
def test_choices_stored_on_the_device_that_make_no_sense_are_ignored(many: Path, browser: Browser, sort: str) -> None:
    for site in serving(many, with_threads=False):
        page, watched = watched_page(browser, site.base)
        page.add_init_script(f"localStorage.setItem('lantern.home', JSON.stringify({{sort: '{sort}', folded: 'x'}}))")
        page.goto(f"{site.base}/")
        assert page.get_by_label("Sort projects").input_value() == "updated"
        assert page.get_by_role("button", name="Projects", exact=True).get_attribute("aria-expanded") == "true"
        assert project_names(page) == PROJECTS[::-1][:8]
        assert watched.problems == []


@pytest.mark.parametrize("width", [375, 768])
def test_a_long_projects_list_fits_a_phone_or_tablet_and_its_filter_doesnt_zoom_a_phone(
    many: Path, browser: Browser, width: int
) -> None:
    for site in serving(many, with_threads=False):
        page, _ = open_page(browser, f"{site.base}/", viewport={"width": width, "height": 800})
        page.get_by_label("Filter projects").wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        sizes = "el => getComputedStyle(el).fontSize"
        for control in (page.get_by_label("Filter projects"), page.get_by_label("Sort projects")):
            if width < 768:  # a phone zooms into smaller text as it takes focus
                assert float(control.evaluate(sizes).removesuffix("px")) >= 16


def test_a_short_projects_list_has_no_filter(site: Site, browser: Browser) -> None:
    page, _ = open_page(browser, f"{site.base}/")
    page.get_by_role("button", name="Projects", exact=True).wait_for()
    assert page.get_by_label("Filter projects").count() == 0


# ── offline ──────────────────────────────────────────────────────────────────

SAVED = """async () => {
  for (const name of await caches.keys()) {
    const list = await (await caches.open(name)).match("/offline.json");
    if (list) return {name, ...(await list.json())};
  }
  return null;
}"""
"""The copy saved on the device, its cache's name and its list; null before one is complete."""


def saved_copy(page: Page) -> dict[str, object]:
    """Wait for the copy of the site to be saved, then give its cache's name and list."""
    until(lambda: page.evaluate(SAVED), seconds=30)
    return page.evaluate(SAVED)


def test_the_offline_list_writes_each_url_as_the_browser_does(tmp_path: Path, browser: Browser) -> None:
    names = ["a b.png", "x#1?.png", "é.png", "(a)&b!.png", "c'd,e;f=g@h~i[j]^k|l.png", '<"`{}>.png', "50%.png"]
    write(tmp_path, dict.fromkeys(names, "x"))
    _list_for_offline(tmp_path)
    listed = sorted(json.loads((tmp_path / "offline.json").read_text(encoding="utf-8"))["files"])
    page = browser.new_page()
    # each name as a link to it is written: the characters a URL can't hold as they are, encoded
    written = [name.replace("%", "%25").replace("#", "%23").replace("?", "%3F") for name in names]
    browsers = page.evaluate("names => names.map(name => new URL(name, 'http://x/').pathname.slice(1))", written)
    page.close()
    assert listed == sorted(browsers)


def test_a_site_read_once_is_read_offline_with_a_note_saying_so(site: Site, browser: Browser) -> None:
    page, watched = open_page(browser, f"{site.base}/", service_workers="allow")
    saved_copy(page)
    page.context.set_offline(True)
    page.goto(f"{site.base}{GALLERY_URL}")  # never opened before
    banner = page.get_by_role("status").filter(has_text="Offline: this is the copy saved on this device on")
    banner.wait_for()
    page.wait_for_selector("div.mermaid")  # drawn by Mermaid itself, from the copy
    page.wait_for_selector(".katex")
    page.goto(f"{site.base}{NOTE_URL}".rstrip("/"))  # without its slash, as a typed address may be
    assert page.url == f"{site.base}{NOTE_URL}"
    page.get_by_role("heading", name="Why limits exist").wait_for()
    page.goto(f"{site.base}/orbit/nowhere/")
    page.get_by_text("This page isn't in the copy saved on this device.").wait_for()
    page.get_by_role("link", name="Open the saved home page").click()
    page.get_by_role("link", name="Rate limits").first.wait_for()
    for scheme in ("default", "slate"):
        page.evaluate(f"document.body.setAttribute('data-md-color-scheme', '{scheme}')")
        violations = Axe().run(page, context={"include": [[".lt-offline"]]}).response["violations"]
        assert violations == [], scheme
    page.context.set_offline(False)
    # the saved home page loads from the site again, on the browser's own online event or on this one
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(page.locator(".lt-offline")).to_have_count(0)
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("button", name="Threads (0)").wait_for()
    assert page.locator(".lt-offline").count() == 0
    assert [problem for problem in watched.problems if "ERR_INTERNET_DISCONNECTED" not in problem] == [
        "Failed to load resource: the server responded with a status of 503 ()"  # the page that isn't saved
    ]


def test_a_site_with_no_saved_copy_says_how_to_save_one_offline(data: Path, browser: Browser, tmp_path: Path) -> None:
    root = shutil.copytree(data / build_loop.CURRENT / build_loop.RENDER_DIR / SITE_DIR, tmp_path / "site")
    (root / "offline.json").unlink()  # nothing to save: the worker is there, the copy never made
    with plain_site(root) as (base, _):
        page, _ = open_page(browser, f"{base}/", service_workers="allow")
        page.evaluate("navigator.serviceWorker.ready")
        page.context.set_offline(True)
        page.goto(f"{base}/tags/")
        page.get_by_text("No copy of the site is saved on this device yet").wait_for()


class _HangingSite(ThreadingHTTPServer):
    """A plain server of a built site that, once told to, stops answering: the site out of reach."""

    daemon_threads = True

    def __init__(self, root: Path) -> None:
        super().__init__(("127.0.0.1", 0), partial(_HangingHandler, directory=str(root)))
        self.hang = threading.Event()
        self.release = threading.Event()
        self.missing: set[str] = set()  # paths it answers 404 for


class _HangingHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        assert isinstance(self.server, _HangingSite)
        if self.server.hang.is_set():
            self.server.release.wait()
            return
        if self.path in self.server.missing:
            self.send_error(404)
            return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")  # as the service sends: else the browser keeps pages for a while
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def plain_site(root: Path) -> Generator[tuple[str, _HangingSite]]:
    """Serve a built site with a plain server on 127.0.0.1; yields its address and the server."""
    server = _HangingSite(root)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()


def test_a_site_that_stops_answering_is_read_from_the_copy_after_a_short_wait(data: Path, browser: Browser) -> None:
    with plain_site((data / build_loop.CURRENT / build_loop.RENDER_DIR / SITE_DIR).resolve()) as (base, server):
        page, _ = open_page(browser, f"{base}/", service_workers="allow")
        saved_copy(page)
        server.hang.set()  # a phone on the tailnet without a connection: requests go out and nothing comes back
        started = time.monotonic()
        page.goto(f"{base}{GALLERY_URL}", wait_until="load", timeout=20_000)
        page.get_by_role("status").filter(has_text="Offline:").wait_for()
        page.wait_for_selector("div.mermaid")
        assert 3.5 < time.monotonic() - started < 10  # one wait for the page; its files come straight from the copy


@contextmanager
def read_from_the_copy(data: Path, browser: Browser) -> Generator[tuple[Page, str, _HangingSite]]:
    """The gallery read from the saved copy, its site not answering; yields the page, the site and its server.

    The site is out of reach by not answering, not by set_offline: the browser's own online event, when
    set_offline(False) fires it, would ask the site in the middle of a test's steps.
    """
    with plain_site((data / build_loop.CURRENT / build_loop.RENDER_DIR / SITE_DIR).resolve()) as (base, server):
        page, _ = open_page(browser, f"{base}/", service_workers="allow")
        saved_copy(page)
        server.hang.set()
        page.goto(f"{base}{GALLERY_URL}", wait_until="load", timeout=20_000)
        page.locator(".lt-offline").wait_for()
        yield page, base, server


def test_a_page_from_the_copy_loads_from_the_site_once_it_answers_again(data: Path, browser: Browser) -> None:
    with read_from_the_copy(data, browser) as (page, _, server):
        banner = page.locator(".lt-offline")
        server.missing.add("/offline.json")  # reached, but answering an error: a proxy whose site is down
        server.hang.clear()
        page.evaluate("window.ltSamePage = true")
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # back in view
        page.wait_for_timeout(500)
        assert page.evaluate("window.ltSamePage") is True  # the copy stays
        server.missing.clear()
        page.evaluate(
            """() => {
              Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
              document.dispatchEvent(new Event('visibilitychange'));
            }"""
        )  # the page going out of view: nothing to show, so nothing asked, though the site would answer
        page.wait_for_timeout(500)
        assert page.evaluate("window.ltSamePage") is True
        page.evaluate("delete document.visibilityState")
        page.evaluate("window.dispatchEvent(new Event('online'))")  # the connection is back, as the browser says
        expect(banner).to_have_count(0)
        page.get_by_role("heading", level=1).wait_for()


def test_a_page_from_the_copy_back_in_view_gives_up_on_a_silent_site_and_asks_again(
    data: Path, browser: Browser
) -> None:
    # A phone resuming the app from the home screen: no online event, only the page back in view.
    with read_from_the_copy(data, browser) as (page, _, server):
        page.evaluate(
            """() => {
              window.ltSamePage = true;
              const ask = window.fetch;
              window.fetch = (...request) => ask(...request).catch((error) => {
                window.ltGaveUp = error.name;
                throw error;
              });
              document.dispatchEvent(new Event('visibilitychange'));
            }"""
        )  # asked, and never answered: given up after a while, so it holds no connection
        page.wait_for_function("window.ltGaveUp === 'TimeoutError'", polling=100, timeout=10_000)
        assert page.evaluate("window.ltSamePage") is True
        server.hang.clear()
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # asked again: the site answers
        expect(page.locator(".lt-offline")).to_have_count(0)


def test_try_again_on_a_page_from_the_copy_loads_it_from_the_site(data: Path, browser: Browser) -> None:
    with read_from_the_copy(data, browser) as (page, base, server):
        server.hang.clear()
        page.get_by_role("link", name="Try again").click()
        expect(page.locator(".lt-offline")).to_have_count(0)
        assert page.url == f"{base}{GALLERY_URL}"


def test_a_new_build_replaces_the_copy_fetching_only_what_changed(data: Path, browser: Browser, tmp_path: Path) -> None:
    copy = tmp_path / "data"
    shutil.copytree(data, copy, symlinks=True)
    for site in serving(copy, with_threads=True):
        rebuild_and_save_again(site, browser, (copy / build_loop.CURRENT / build_loop.RENDER_DIR / SITE_DIR).resolve())


def rebuild_and_save_again(site: Site, browser: Browser, root: Path) -> None:
    page, _ = open_page(browser, f"{site.base}/", service_workers="allow")
    first = saved_copy(page)
    page_file = root / NOTE_URL.strip("/") / "index.html"
    page_file.write_text(page_file.read_text(encoding="utf-8").replace("Why limits exist", "Why limits exist, rebuilt"))
    _list_for_offline(root)
    fetched: list[str] = []
    page.context.on("request", lambda request: fetched.append(request.url) if request.service_worker else None)
    page.evaluate("navigator.serviceWorker.controller.postMessage('save')")  # as the next visit would
    until(lambda: page.evaluate(SAVED)["version"] != first["version"], seconds=30)
    assert sorted(url.removeprefix(site.base) for url in fetched) == ["/offline.json", NOTE_URL]
    assert len(page.evaluate("caches.keys()")) == 1  # the old copy is gone
    page.context.set_offline(True)
    page.goto(f"{site.base}{NOTE_URL}")
    page.get_by_role("heading", name="Why limits exist, rebuilt").wait_for()


def test_a_save_that_fails_keeps_the_last_copy_and_a_same_version_saves_nothing(
    data: Path, browser: Browser, tmp_path: Path
) -> None:
    root = shutil.copytree(data / build_loop.CURRENT / build_loop.RENDER_DIR / SITE_DIR, tmp_path / "site")
    with plain_site(root) as (base, server):
        page, _ = open_page(browser, f"{base}/", service_workers="allow")
        first = saved_copy(page)
        with page.context.expect_event("requestfinished", lambda request: request.url.endswith("/offline.json")):
            page.evaluate("navigator.serviceWorker.controller.postMessage('save')")  # nothing new to save
        page.evaluate("new Promise(resolve => setTimeout(resolve, 500))")
        assert page.evaluate(SAVED) == first  # the same copy, not saved again
        page_file = root / NOTE_URL.strip("/") / "index.html"
        page_file.write_text("changed", encoding="utf-8")
        _list_for_offline(root)
        server.missing.add(NOTE_URL)  # listed, but not found when the worker asks for it
        with page.context.expect_event("requestfinished", lambda request: request.url.endswith(NOTE_URL)):
            page.evaluate("navigator.serviceWorker.controller.postMessage('save')")
        page.evaluate("new Promise(resolve => setTimeout(resolve, 500))")
        assert page.evaluate(SAVED) == first
        page.context.set_offline(True)
        page.goto(f"{base}{NOTE_URL}")
        page.get_by_role("heading", name="Why limits exist").wait_for()  # read from the last complete copy


# ── accessibility ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("scheme", ["default", "slate"])
def test_the_page_its_header_sidebars_and_card_pass_axe(site: Site, browser: Browser, scheme: str) -> None:
    stored(site, REPEATED, prefix="When the limit is reached it waits; then")
    for url in (f"{site.base}{GALLERY_URL}", f"{site.base}{NOTE_URL}", f"{site.base}/", f"{site.base}/tags/"):
        page, _ = open_page(browser, url, reduced_motion="reduce")  # colours, not ones fading in
        page.evaluate(f"document.body.setAttribute('data-md-color-scheme', '{scheme}')")
        if url.endswith(NOTE_URL):
            page.locator("mark.lt-mark").click()
            page.get_by_label("Reply").wait_for()
            select(page, "GitHub allows")
            page.get_by_role("button", name="Discuss", exact=True).wait_for()
        elif url.endswith(GALLERY_URL):
            page.wait_for_selector("div.mermaid")
        parts = {"include": [[".md-header"], [".md-sidebar"], [".md-content"], [".lt-card"], [".lt-toolbar"]]}
        violations = Axe().run(page, context=parts, options={"runOnly": ["wcag2a", "wcag2aa"]}).response["violations"]
        found = [
            f"{violation['id']} {node['target']}: {node['failureSummary']}"
            for violation in violations
            for node in violation["nodes"]
        ]
        assert found == [], "\n".join(found)
