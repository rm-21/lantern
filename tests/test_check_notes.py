"""Front matter and body rules."""

from helpers import Run, note, rules


def test_good_note_is_clean(run: Run) -> None:
    body = "Intro.\n\n## How it works\n\n```python\nprint(1)\n```\n\n> [!tip]\n> A tip.\n"
    assert run({"orbit/a.md": note(body, extra="tags: [nse, fetching]\norder: 2\n")}) == []


def test_missing_front_matter(run: Run) -> None:
    assert rules(run({"orbit/a.md": "Just text.\n"})) == [("orbit/a.md", 1, "front-matter")]


def test_an_impossible_date_is_a_finding_not_a_crash(run: Run) -> None:
    (found,) = run({"orbit/a.md": "---\nid: 01JF3K8V2M\ntitle: A\nsummary: S\nwhen: 2024-13-45\n---\nBody.\n"})
    assert found.rule == "front-matter"
    assert "isn't valid YAML: month must be in 1..12" in found.message


def test_front_matter_nested_past_pythons_stack_is_a_finding_not_a_crash(run: Run) -> None:
    deep = "[" * 5000 + "]" * 5000
    (found,) = run({"orbit/a.md": f"---\nid: 01JF3K8V2M\ntitle: A\nsummary: S\ntags: {deep}\n---\nBody.\n"})
    assert found.rule == "front-matter"
    assert "nested too deeply" in found.message


def test_unclosed_front_matter_says_so(run: Run) -> None:
    (found,) = run({"orbit/a.md": "---\nid: 01JF3K8V2M\ntitle: A\nsummary: S\nBody.\n"})
    assert (found.line, found.rule) == (1, "front-matter")
    assert "never closed" in found.message


def test_front_matter_problems_point_at_their_lines(run: Run) -> None:
    text = "---\nid: 01JF3K8V2M\ntitle: A\nsummary: ''\ntags: Bad\ncolour: red\n---\nBody.\n"
    assert rules(run({"orbit/a.md": text})) == [
        ("orbit/a.md", 4, "front-matter"),
        ("orbit/a.md", 5, "front-matter"),
        ("orbit/a.md", 6, "front-matter"),
    ]


def test_bad_id_is_its_own_rule(run: Run) -> None:
    assert rules(run({"orbit/a.md": note(note_id="abc")})) == [("orbit/a.md", 2, "id")]


def test_duplicate_ids_within_a_project(run: Run) -> None:
    files = {"orbit/a.md": note(), "orbit/b/c.md": note(), "moon/d.md": note()}
    assert rules(run(files)) == [("orbit/a.md", 2, "id"), ("orbit/b/c.md", 2, "id")]
    assert rules(run(files, scope=["orbit/a.md"])) == [("orbit/a.md", 2, "id")]


def test_a_note_with_broken_front_matter_takes_no_part_in_duplicate_ids(run: Run) -> None:
    files = {"orbit/a.md": note(), "orbit/b.md": note(extra="colour: red\n")}
    assert rules(run(files)) == [("orbit/b.md", 5, "front-matter")]


def test_title_heading_is_refused(run: Run) -> None:
    assert rules(run({"orbit/a.md": note("# Title\n\nText.\n\nAlso\n===\n")})) == [
        ("orbit/a.md", 6, "title-heading"),
        ("orbit/a.md", 10, "title-heading"),
    ]


def test_callout_kinds(run: Run) -> None:
    body = "> [!NOTE]\n> ok\n\n> [!warning]\n> ok\n\n> [!danger]\n> no\n"
    assert rules(run({"orbit/a.md": note(body)})) == [("orbit/a.md", 12, "callout")]


def test_code_fences_need_a_language_and_a_close(run: Run) -> None:
    body = "```\nx\n```\n\n```python\ny\n"
    assert rules(run({"orbit/a.md": note(body)})) == [
        ("orbit/a.md", 6, "code-fence"),
        ("orbit/a.md", 10, "code-fence"),
    ]
