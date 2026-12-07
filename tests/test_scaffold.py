"""``lantern new`` and ``lantern init`` (DESIGN.md §3.1, §3.2)."""

from pathlib import Path, PurePosixPath

import pytest
import yaml
from helpers import folder_tree_check, git, note, write

from lantern import config, scaffold, space
from lantern.check import load_manifest

ISLAND_CLASS = load_manifest().island_class
CONFIG = "version: 1\nproject_id: 7Q2MX9KD4T\nname: orbit\ntitle: Orbit\nsummary: S.\nroot: docs\n"


@pytest.fixture
def project(tmp_path: Path) -> config.ProjectConfig:
    return config.load(write(tmp_path / "project", {"lantern.yaml": CONFIG, "docs/.keep": ""}))


def test_new_makes_a_note_from_the_template(project: config.ProjectConfig) -> None:
    path = scaffold.new_note(project, "Rate limits: the NSE's APIs", folder="fetching", file=None)
    assert path == project.root_dir / "fetching/rate-limits-the-nse-s-apis.md"
    block = space.split_front_matter(path.read_text())
    assert block is not None
    fields = yaml.safe_load(block.text)
    assert space.is_id(fields["id"])
    assert fields["title"] == "Rate limits: the NSE's APIs"
    assert fields["summary"] == ""
    assert "## How it works" in block.body
    findings = folder_tree_check({"orbit/n.md": path.read_text()})
    assert [(finding.rule, "summary" in finding.message) for finding in findings] == [("front-matter", True)]


@pytest.mark.parametrize(
    ("title", "folder", "file", "message"),
    [
        (" ", None, None, "the title is empty"),
        ("日本", None, None, "choose a name with --file"),
        ("T", None, "Bad.md", "--file 'Bad.md' must be"),
        ("T", None, "x.txt", "--file 'x.txt' must be"),
        ("T", None, ".md", "--file '.md' must be"),
        ("T", "../up", None, "--dir '../up' must be"),
        ("T", "notes", None, "--dir 'notes' is a file"),
        ("T", "assets/charts", None, "notes can't live in assets/"),
    ],
)
def test_new_refuses_unusable_names(
    project: config.ProjectConfig, title: str, folder: str | None, file: str | None, message: str
) -> None:
    write(project.root_dir, {"notes": "a file where a folder would go\n"})
    with pytest.raises(scaffold.ScaffoldError, match=message):
        scaffold.new_note(project, title, folder=folder, file=file)


def test_new_never_overwrites(project: config.ProjectConfig) -> None:
    scaffold.new_note(project, "T", folder=None, file="t.md")
    with pytest.raises(scaffold.ScaffoldError, match="already exists"):
        scaffold.new_note(project, "Other", folder=None, file="t.md")


HEADED = "# Rate limits\n\nWhy requests get blocked.\n"
WITH_META = "---\ntitle: Kept\ntags: [a]\n---\n# Also a heading\n\nText.\n"


@pytest.mark.parametrize("folder", [None, "sub"])  # the file, then a folder to make
def test_new_says_what_it_cant_write(project: config.ProjectConfig, folder: str | None) -> None:
    project.root_dir.chmod(0o500)
    try:
        with pytest.raises(scaffold.ScaffoldError, match=r"can't be written \(Permission denied\)"):
            scaffold.new_note(project, "T", folder=folder, file=None)
    finally:
        project.root_dir.chmod(0o700)


def test_init_that_cant_write_a_note_leaves_no_config_behind(tmp_path: Path) -> None:
    root = write(tmp_path / "p", {"notes/a.md": "Text.\n"})
    plan = scaffold.plan_init(root, island_class=ISLAND_CLASS)
    (root / "notes/a.md").chmod(0o400)
    try:
        with pytest.raises(scaffold.ScaffoldError, match=r"notes/a\.md can't be written"):
            scaffold.write_init(root, plan)
    finally:
        (root / "notes/a.md").chmod(0o600)
    assert not (root / config.CONFIG_NAME).exists()  # so `lantern init --write` can run again


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("---\ntitle: [unclosed\n---\nText.\n", "its front matter isn't valid YAML"),
        ("---\ndate: 2024-13-45\n---\nText.\n", "its front matter isn't valid YAML"),
        ("---\n- a list\n---\nText.\n", "its front matter isn't a YAML mapping"),
        (b"---\ntitle: \xff\n---\n", "it isn't UTF-8 text"),
    ],
)
def test_init_leaves_a_note_it_cant_read_alone(tmp_path: Path, content: str | bytes, reason: str) -> None:
    root = write(tmp_path / "p", {"notes/a.md": content, "notes/b.md": "Text.\n"})
    plan = scaffold.plan_init(root, island_class=ISLAND_CLASS)
    left = plan.notes[0]
    assert left.changes == (f"left alone: {reason}; fix it by hand",)
    scaffold.write_init(root, plan)
    assert (root / "notes/a.md").read_bytes() == (content if isinstance(content, bytes) else content.encode())


def test_init_proposes_a_config_and_front_matter(tmp_path: Path) -> None:
    root = write(
        tmp_path / "my-project",
        {
            "README.md": "# Readme\n",
            "CLAUDE.md": "rules\n",
            "docs/learn/plans/next.md": "# Plan\n",
            "docs/learn/rate.md": HEADED,
            "docs/learn/sub/meta.md": WITH_META,
            "docs/learn/sub/untitled-note.md": "Just text.\n",
            "docs/learn/broken.md": "---\ntitle: x\n",
            "docs/learn/assets/c.png": "png",
        },
    )
    plan = scaffold.plan_init(root, island_class=ISLAND_CLASS)
    proposed = yaml.safe_load(plan.config_text)
    assert proposed["name"] == "my-project"
    assert proposed["root"] == "docs/learn"
    assert proposed["include"] == ["broken.md", "rate.md", "sub/meta.md", "sub/untitled-note.md", "assets/**"]
    assert space.is_id(proposed["project_id"])
    by_path = {str(plan_note.path): plan_note for plan_note in plan.notes}
    rate, meta = by_path["docs/learn/rate.md"], by_path["docs/learn/sub/meta.md"]
    assert rate.text is not None
    assert meta.text is not None
    assert rate.changes[0] == "add front matter"
    assert "title 'Rate limits' from its heading, which is removed" in rate.changes
    assert rate.text.endswith('title: Rate limits\nsummary: ""\n---\nWhy requests get blocked.\n')
    assert meta.text.startswith("---\ntitle: Kept\ntags: [a]\nid: ")
    assert meta.text.endswith('summary: ""\n---\n# Also a heading\n\nText.\n')
    assert "title 'Untitled note' from the file name" in by_path["docs/learn/sub/untitled-note.md"].changes
    broken = by_path["docs/learn/broken.md"]
    assert (broken.changes, broken.text) == (("left alone: its front matter is never closed; fix it by hand",), None)
    assert not (root / "lantern.yaml").exists()

    scaffold.write_init(root, plan)
    loaded = yaml.safe_load((root / "lantern.yaml").read_text())
    assert loaded == proposed
    assert (root / "docs/learn/rate.md").read_text() == rate.text
    assert (root / "docs/learn/broken.md").read_text() == "---\ntitle: x\n"


def test_init_leaves_git_ignored_files_out_and_refuses_uncommitted_notes(tmp_path: Path, git_home: Path) -> None:
    repo = write(tmp_path / "repo", {".gitignore": "draft.md\n", "p/a.md": "# A\n", "p/draft.md": "# D\n"})
    git(repo, "init", "--quiet")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", "start")
    root = repo / "p"  # a project in a subfolder: git reports paths from the repo's top
    write(root, {"a.md": "# A changed\n"})
    plan = scaffold.plan_init(root, island_class=ISLAND_CLASS)
    assert [plan_note.path for plan_note in plan.notes] == [PurePosixPath("a.md")]
    with pytest.raises(scaffold.ScaffoldError, match=r"uncommitted changes.*\n  a\.md"):
        scaffold.write_init(root, plan)
    assert not (root / "lantern.yaml").exists()


@pytest.mark.parametrize("skipped", [f"{stem.upper()}.md" for stem in sorted(scaffold.SKIPPED_STEMS)])
def test_init_leaves_out_files_that_arent_notes(tmp_path: Path, skipped: str) -> None:
    root = write(tmp_path / "p", {skipped: "x\n", "readme-notes.md": "x\n", "planning.md": "x\n"})
    found = [str(planned.path) for planned in scaffold.plan_init(root, island_class=ISLAND_CLASS).notes]
    assert found == ["planning.md", "readme-notes.md"]


@pytest.mark.parametrize("folder", [name.capitalize() for name in sorted(scaffold.SKIPPED_FOLDERS)])
def test_init_leaves_out_plan_folders(tmp_path: Path, folder: str) -> None:
    root = write(tmp_path / "p", {f"{folder}/next.md": "x\n", "planning/a.md": "x\n"})
    assert [planned.path for planned in scaffold.plan_init(root, island_class=ISLAND_CLASS).notes] == [
        PurePosixPath("planning/a.md")
    ]


@pytest.mark.parametrize("in_git", [True, False])
def test_init_leaves_out_hidden_folders_and_source_code(tmp_path: Path, git_home: Path, in_git: bool) -> None:
    root = write(
        tmp_path / "p",
        {
            ".claude/skills/review/SKILL.md": "x\n",
            "src/app/notes.md": "x\n",
            "lib/pkg/__init__.py": "",
            "lib/pkg/sub/data.md": "x\n",
            "lib/notes.md": "x\n",
            "docs/a.md": "x\n",
        },
    )
    if in_git:
        git(root, "init", "--quiet")
        git(root, "add", "--all")  # git lists hidden folders too: they are left out all the same
    assert [str(planned.path) for planned in scaffold.plan_init(root, island_class=ISLAND_CLASS).notes] == [
        "docs/a.md",
        "lib/notes.md",
    ]


def test_init_takes_only_the_files_and_folders_named(tmp_path: Path) -> None:
    root = write(tmp_path / "p", {"docs/a.md": "x\n", "docs/sub/b.md": "x\n", "other/c.md": "x\n"})
    plan = scaffold.plan_init(
        root, island_class=ISLAND_CLASS, only=[PurePosixPath("docs/sub"), PurePosixPath("other/c.md")]
    )
    assert [str(planned.path) for planned in plan.notes] == ["docs/sub/b.md", "other/c.md"]
    assert yaml.safe_load(plan.config_text)["include"] == ["docs/sub/b.md", "other/c.md"]
    with pytest.raises(scaffold.ScaffoldError, match=r"no notes in gone, docs/sub/b\.m: name files or folders"):
        scaffold.plan_init(root, island_class=ISLAND_CLASS, only=[PurePosixPath("gone"), PurePosixPath("docs/sub/b.m")])


def test_init_refuses_an_existing_config_and_a_project_without_notes(tmp_path: Path) -> None:
    with pytest.raises(scaffold.ScaffoldError, match="no Markdown notes"):
        scaffold.plan_init(write(tmp_path / "empty", {"README.md": "x\n"}), island_class=ISLAND_CLASS)
    with pytest.raises(scaffold.ScaffoldError, match="already exists"):
        scaffold.plan_init(
            write(tmp_path / "done", {"lantern.yaml": CONFIG, "a.md": note()}), island_class=ISLAND_CLASS
        )


@pytest.mark.parametrize(
    ("front", "expected"),
    [
        ('id: A000000001\ntitle: T\nsummary: ""\n', []),  # as `lantern new` writes it
        ("id: A000000001\ntitle: T\nsummary:\n", []),
        ('id:\ntitle: ""\nsummary: S.\n', ["add id", "title 'T' from the file name"]),
        ("", ["add id", "title 'T' from the file name", "add an empty summary: write one"]),
    ],
)
def test_init_fills_empty_fields_in_place(tmp_path: Path, front: str, expected: list[str]) -> None:
    root = write(tmp_path / "p", {"t.md": f"---\n{front}---\nText.\n"})
    (planned,) = scaffold.plan_init(root, island_class=ISLAND_CLASS).notes
    without_ids = [change.rsplit(" ", 1)[0] if change.startswith("add id ") else change for change in planned.changes]
    assert without_ids == expected
    text = planned.text if expected else (root / "t.md").read_text()
    assert (planned.text is None) == (not expected)
    assert text is not None
    block = space.split_front_matter(text)
    assert block is not None
    assert [line.split(":")[0] for line in block.text.splitlines()] == ["id", "title", "summary"]
    fields = yaml.safe_load(block.text)
    assert space.is_id(fields["id"])
    assert fields["title"] == "T"


@pytest.mark.parametrize(
    ("folder", "name", "title"),
    [
        ("2024", "2024-notes", "2024"),
        ("2024-13-45", "2024-13-45-notes", "2024 13 45"),
        ("yes", "yes-notes", "Yes"),
        ("assets", "assets-notes", "Assets"),
        ("lantern", "lantern-notes", "Lantern"),
        ("My Notes", "my-notes", "My Notes"),
        ("rate_limits-api", "rate-limits-api", "Rate Limits Api"),
        ("_", "notes", "_"),
    ],
)
def test_init_proposes_a_config_lantern_can_load(tmp_path: Path, folder: str, name: str, title: str) -> None:
    root = write(tmp_path / folder, {"a.md": "# A\n\nText.\n"})
    scaffold.write_init(root, scaffold.plan_init(root, island_class=ISLAND_CLASS))
    proposed = (root / "lantern.yaml").read_text()
    (root / "lantern.yaml").write_text(proposed.replace('summary: ""', "summary: S."))  # the writer's part
    loaded = config.load(root)
    assert (loaded.name, loaded.title) == (name, title)
    planned = (root / "a.md").read_text()
    findings = folder_tree_check({f"{name}/a.md": planned})
    assert [(finding.rule, "summary" in finding.message) for finding in findings] == [("front-matter", True)]
