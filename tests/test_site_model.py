"""The site model: projects, menu order, tags, recent pages and the note index."""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import pytest
from helpers import note, project_file, write

from lantern.site.model import NoteEntry, Page, Section, build_model, load_note_index, write_note_index

DAY = datetime(2026, 12, 1, tzinfo=UTC)
IDS = iter(f"N{number:09d}" for number in range(1000))


def page(title: str, *, order: int | None = None, tags: str = "[]") -> str:
    extra = "" if order is None else f"order: {order}\n"
    return note(note_id=next(IDS), title=title, extra=f"tags: {tags}\n{extra}")


def space_dir(tmp_path: Path, files: dict[str, str]) -> Path:
    return write(tmp_path / "space", files)


def dates(root: Path, newest: str = "") -> dict[PurePosixPath, datetime]:
    paths = [PurePosixPath(path.relative_to(root).as_posix()) for path in root.rglob("*.md")]
    return {path: DAY + (timedelta(days=1) if str(path) == newest else timedelta()) for path in paths}


def titles(section: Section) -> list[str | tuple[str, list]]:
    return [entry.meta.title if isinstance(entry, Page) else (entry.title, titles(entry)) for entry in section.entries]


def test_menu_puts_ordered_entries_first_then_the_rest_by_title(tmp_path: Path) -> None:
    root = space_dir(
        tmp_path,
        {
            "orbit/.lantern.json": project_file("Orbit"),
            "orbit/zeta.md": page("Zeta"),
            "orbit/alpha.md": page("alpha"),
            "orbit/second.md": page("Second", order=2),
            "orbit/fetching/index.md": page("Fetching", order=1),
            "orbit/fetching/b.md": page("B"),
            "orbit/fetching/deep/x.md": page("X"),
            "orbit/assets/d.csv": "a\n1\n",
        },
    )
    (project,) = build_model(root, dates(root)).projects
    assert titles(project.menu) == [("Fetching", ["B", ("deep", ["X"])]), "Second", "alpha", "Zeta"]
    assert project.menu.index is None
    assert project.menu.title == "Orbit"
    assert [page.meta.title for page in project.pages] == ["Fetching", "B", "X", "Second", "alpha", "Zeta"]
    assert project.files == (PurePosixPath("orbit/assets/d.csv"),)


def test_pages_have_their_page_url_and_key(tmp_path: Path) -> None:
    root = space_dir(
        tmp_path,
        {
            "orbit/.lantern.json": project_file("Orbit"),
            "orbit/index.md": page("Orbit home"),
            "orbit/fetching/rate-limits.md": page("Limits"),
        },
    )
    model = build_model(root, dates(root))
    index, note = model.pages
    assert (index.page, index.url) == ("orbit/index", "/orbit/")
    assert (note.page, note.url, note.project) == (
        "orbit/fetching/rate-limits",
        "/orbit/fetching/rate-limits/",
        "orbit",
    )
    assert note.key == f"orbit/{note.meta.id}"
    assert model.projects[0].menu.index == index
    assert model.projects[0].menu.title == "Orbit"  # the project's title, not its index page's


def test_projects_sort_by_title_and_dates_become_utc(tmp_path: Path) -> None:
    root = space_dir(
        tmp_path,
        {
            "b/.lantern.json": project_file("alpha"),
            "b/n.md": page("N"),
            "a/.lantern.json": project_file("Beta"),
        },
    )
    india = timezone(timedelta(hours=5, minutes=30))
    model = build_model(root, {PurePosixPath("b/n.md"): datetime(2026, 12, 1, 10, 0, tzinfo=india)})
    assert [project.name for project in model.projects] == ["b", "a"]
    assert model.pages[0].updated == datetime(2026, 12, 1, 4, 30, tzinfo=UTC)
    assert model.projects[0].updated == model.pages[0].updated
    assert model.projects[1].updated is None


def test_tags_and_recent_pages(tmp_path: Path) -> None:
    root = space_dir(
        tmp_path,
        {
            "orbit/.lantern.json": project_file("Orbit"),
            "orbit/b.md": page("B", tags="[nse, fetching, nse]"),
            "orbit/a.md": page("A", tags="[nse]"),
            "orbit/c.md": page("C"),
        },
    )
    model = build_model(root, dates(root, newest="orbit/c.md"))
    assert {tag: [page.meta.title for page in pages] for tag, pages in model.tags().items()} == {
        "fetching": ["B"],
        "nse": ["A", "B"],
    }
    assert [page.meta.title for page in model.recent()] == ["C", "A", "B"]
    assert next(page for page in model.pages if page.meta.title == "B").tags == ("nse", "fetching")


def test_recent_keeps_the_newest_ten(tmp_path: Path) -> None:
    files = {"orbit/.lantern.json": project_file("Orbit")} | {
        f"orbit/n{n:02d}.md": page(f"N{n:02d}") for n in range(12)
    }
    root = space_dir(tmp_path, files)
    updated = {PurePosixPath(f"orbit/n{n:02d}.md"): DAY + timedelta(hours=n) for n in range(12)}
    assert [page.meta.title for page in build_model(root, updated).recent()] == [f"N{n:02d}" for n in range(11, 1, -1)]


def test_note_index_round_trips(tmp_path: Path) -> None:
    root = space_dir(tmp_path, {"orbit/.lantern.json": project_file("Orbit"), "orbit/sub/n.md": page("N")})
    model = build_model(root, dates(root))
    file = tmp_path / "ids.json"
    write_note_index(model, file)
    key = model.pages[0].key
    assert load_note_index(file) == {key: NoteEntry("orbit/sub/n", "orbit/sub/n.md")}


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"orbit/n.md": page("N")}, r"orbit/\.lantern\.json is missing"),
        ({"orbit/.lantern.json": "[]", "orbit/n.md": page("N")}, "must be a JSON object"),
        ({"orbit/.lantern.json": "{"}, r"orbit/\.lantern\.json: Expecting property name"),
        (
            {"orbit/.lantern.json": json.dumps({"project_id": "x", "title": "T", "summary": "S"})},
            "project_id 'x' isn't an id",
        ),
        (
            {"orbit/.lantern.json": json.dumps({"project_id": "P000000001", "title": " ", "summary": "S"})},
            "'title' must be non-empty text",
        ),
        (
            {"orbit/.lantern.json": json.dumps({"project_id": "P000000001", "title": "T", "summary": 3})},
            "'summary' must be non-empty text",
        ),
        ({"orbit/.lantern.json": project_file("Orbit"), "orbit/n.md": "no front matter\n"}, r"orbit/n\.md: its front"),
        ({"tags/.lantern.json": project_file("Tags")}, r"project folder 'tags': 'tags' is reserved by the site"),
        ({"Orbit/.lantern.json": project_file("Orbit")}, r"project folder 'Orbit': must be lowercase"),
    ],
)
def test_bad_trees_are_refused_by_name(tmp_path: Path, files: dict[str, str], message: str) -> None:
    root = space_dir(tmp_path, files)
    with pytest.raises(ValueError, match=message):
        build_model(root, dates(root))


@pytest.mark.parametrize("when", [None, datetime(2026, 12, 1)])  # noqa: DTZ001 - the naive date under test
def test_a_note_needs_an_aware_date(tmp_path: Path, when: datetime | None) -> None:
    root = space_dir(tmp_path, {"orbit/.lantern.json": project_file("Orbit"), "orbit/n.md": page("N")})
    updated = {} if when is None else {PurePosixPath("orbit/n.md"): when}
    with pytest.raises(ValueError, match=r"orbit/n\.md: no time-zone aware date"):
        build_model(root, updated)


def test_files_outside_projects_are_ignored(tmp_path: Path) -> None:
    root = space_dir(tmp_path, {".lantern/meta.yaml": "format: 1\n", "README.md": "hi\n"})
    assert build_model(root, {}).projects == ()
