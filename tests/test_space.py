from pathlib import PurePosixPath

import pytest

from lantern import space


def test_new_id_is_a_valid_id() -> None:
    ids = {space.new_id() for _ in range(200)}
    assert all(space.is_id(note_id) for note_id in ids)
    assert len(ids) == 200


def test_new_id_is_never_all_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    draws = iter("0" * space.ID_LENGTH + "A" * space.ID_LENGTH)
    monkeypatch.setattr(space.secrets, "choice", lambda _alphabet: next(draws))
    assert space.new_id() == "A" * space.ID_LENGTH


def test_lines_split_only_where_an_editor_does() -> None:
    assert space.lines("a\x0cb\u2028c\r\nd\re\nf\n") == ["a\x0cb\u2028c", "d", "e", "f"]
    assert space.lines("") == []


@pytest.mark.parametrize("value", ["01JF3K8V2M", "7Q2MX9KD4T"])
def test_is_id_accepts_crockford(value: str) -> None:
    assert space.is_id(value)


@pytest.mark.parametrize(
    "value",
    ["01JF3K8V2", "01JF3K8V2MX", "01JF3K8V2M\n", "0123456789", "01jf3k8v2m", "01JF3K8V2I", "01JF3K8V2U", 12, None],
)
def test_is_id_refuses_others(value: object) -> None:
    assert not space.is_id(value)


@pytest.mark.parametrize("name", ["orbit", "trading-notes", "a1"])
def test_name_problem_accepts_slugs(name: str) -> None:
    assert space.name_problem(name) is None


@pytest.mark.parametrize(
    "name", ["Orbit", "orbit\n", "_x", ".x", "a--b", "-a", "a b", "assets", "api", "lantern", "", None]
)
def test_name_problem_refuses_bad_and_reserved(name: object) -> None:
    assert space.name_problem(name) is not None


def test_split_front_matter() -> None:
    block = space.split_front_matter("---\nid: X\ntitle: T\n---\nbody\nmore\n")
    assert block is not None
    assert block.text == "id: X\ntitle: T\n"
    assert block.first_line == 2
    assert block.body == "body\nmore\n"
    assert block.body_line == 5


@pytest.mark.parametrize("text", ["no front matter\n", "---\nid: X\n", "", "--- \nnot closed"])
def test_split_front_matter_none_without_a_closed_block(text: str) -> None:
    assert space.split_front_matter(text) is None


def test_read_note_meta_refuses_a_tag_or_id_ending_in_a_newline() -> None:
    _, problems = space.read_note_meta('id: "01JF3K8V2M\\n"\ntitle: T\nsummary: S\ntags: ["a\\n"]\n')
    assert [problem.field for problem in problems] == ["id", "tags"]


def test_read_note_meta_never_asks_to_quote_an_all_digit_id() -> None:
    for text in ("id: 1234567890\n", "id: '1234567890'\n"):
        _, problems = space.read_note_meta(text + "title: T\nsummary: S\n")
        (problem,) = problems
        assert problem.field == "id"
        assert "lantern new" in problem.fix


def test_split_front_matter_counts_only_real_line_breaks() -> None:
    block = space.split_front_matter("---\ntitle: a\x0cb\n---\nx\u2028y\nz\n")
    assert block is not None
    assert (block.text, block.body, block.body_line) == ("title: a\x0cb\n", "x\u2028y\nz\n", 4)


def test_read_note_meta_valid() -> None:
    meta, problems = space.read_note_meta("id: 01JF3K8V2M\ntitle: T\nsummary: S\ntags: [nse, fetching]\norder: 3\n")
    assert problems == []
    assert meta == space.NoteMeta(id="01JF3K8V2M", title="T", summary="S", tags=("nse", "fetching"), order=3)


def test_read_note_meta_reports_every_problem() -> None:
    meta, problems = space.read_note_meta("id: nope\ntitle: ''\ntags: [Bad Tag]\norder: true\ncolour: red\n")
    assert meta is None
    assert sorted(problem.field or "" for problem in problems) == ["colour", "id", "order", "summary", "tags", "title"]


@pytest.mark.parametrize("text", ["a: [", "- a\n- b\n", "just text"])
def test_read_note_meta_refuses_non_mapping_or_bad_yaml(text: str) -> None:
    meta, problems = space.read_note_meta(text)
    assert meta is None
    assert [problem.field for problem in problems] == [None]


@pytest.mark.parametrize(
    ("path", "url"),
    [
        ("orbit/fetching/rate-limits.md", "/orbit/fetching/rate-limits/"),
        ("orbit/fetching/index.md", "/orbit/fetching/"),
        ("orbit/index.md", "/orbit/"),
        ("index.md", "/"),
    ],
)
def test_url_of(path: str, url: str) -> None:
    assert space.url_of(PurePosixPath(path)) == url


def test_note_and_asset_paths() -> None:
    assert space.is_note(PurePosixPath("orbit/a.md"))
    assert not space.is_note(PurePosixPath("orbit/assets/a.md"))
    assert not space.is_note(PurePosixPath("top.md"))
    assert not space.is_note(PurePosixPath(".lantern/meta.yaml"))
    assert space.is_asset(PurePosixPath("orbit/assets/x.png"))
    assert not space.is_asset(PurePosixPath("orbit/fetching/assets/x.png"))


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("Rate limits & API keys", "rate-limits-api-keys"),
        ("Café déjà vu", "cafe-deja-vu"),
        ("  Spaces   and -- dashes ", "spaces-and-dashes"),
        ("snake_case stays", "snake_case-stays"),
        ("!!!", ""),
    ],
)
def test_heading_slug(text: str, slug: str) -> None:
    assert space.heading_slug(text) == slug


def test_heading_anchors_number_repeats_and_empties() -> None:
    assert space.heading_anchors(["Setup", "Setup", "Setup", "!!!", "Setup_1"]) == [
        "setup",
        "setup_1",
        "setup_2",
        "_1",
        "setup_3",
    ]
