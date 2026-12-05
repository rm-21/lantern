import re
from pathlib import Path, PurePosixPath

import pytest
from helpers import write

from lantern import config

VALID = """\
version: 1
project_id: 7Q2MX9KD4T
name: orbit
title: Orbit
summary: Trading research platform.
root: docs/learn
include: ["**/*.md", "assets/**"]
exclude: ["scratch/**"]
"""


def test_load_valid(tmp_path: Path) -> None:
    write(tmp_path, {"lantern.yaml": VALID, "docs/learn/a.md": ""})
    loaded = config.load(tmp_path)
    assert loaded.name == "orbit"
    assert loaded.root == PurePosixPath("docs/learn")
    assert loaded.root_dir == tmp_path / "docs/learn"
    assert loaded.include == ("**/*.md", "assets/**")


def test_load_lists_every_problem(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "lantern.yaml": (
                "version: 2\nproject_id: x\nname: Api\ntitle: ''\nroot: ../up\ninclude: ['/abs']\nextra: 1\n"
            ),
        },
    )
    with pytest.raises(config.ConfigError) as raised:
        config.load(tmp_path)
    message = str(raised.value)
    problems = message.splitlines()[1:]
    assert problems == [
        "  - unknown field 'extra': the fields are version, project_id, name, title, summary, root, include, exclude",
        "  - version must be 1",
        "  - project_id must be the 10-character id `lantern init` made; never change it",
        "  - name must be lowercase letters and digits joined by single hyphens, e.g. 'orbit' or 'trading-notes'",
        "  - title must be a non-empty string",
        "  - summary must be a non-empty string",
        "  - root must stay inside the project folder: no leading '/', no '..'",
        "  - include pattern '/abs' must stay inside root: no leading '/', no '..'",
    ]


def test_root_include_and_exclude_have_defaults(tmp_path: Path) -> None:
    minimal = "version: 1\nproject_id: 7Q2MX9KD4T\nname: orbit\ntitle: Orbit\nsummary: S.\n"
    write(tmp_path, {"lantern.yaml": minimal})
    loaded = config.load(tmp_path)
    assert (loaded.root, loaded.include, loaded.exclude) == (PurePosixPath("."), ("**/*.md",), ())


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("include: '**/*.md'", "include must be a list of glob patterns"),
        ("exclude: {a: b}", "exclude must be a list of glob patterns"),
        ("include: [5]", "include pattern 5 must be a non-empty path or glob pattern"),
        ("root: missing", "root 'missing' isn't a folder in"),
    ],
)
def test_load_refuses_bad_values(tmp_path: Path, line: str, expected: str) -> None:
    write(tmp_path, {"lantern.yaml": VALID.replace("root: docs/learn", "root: .") + line + "\n"})
    with pytest.raises(config.ConfigError, match=re.escape(expected)):
        config.load(tmp_path)


@pytest.mark.parametrize("version", ["true", "1.0", "'1'"])
def test_load_refuses_a_version_that_only_equals_1(tmp_path: Path, version: str) -> None:
    write(
        tmp_path,
        {"lantern.yaml": VALID.replace("root: docs/learn", "root: .").replace("version: 1", f"version: {version}")},
    )
    with pytest.raises(config.ConfigError, match="version must be 1"):
        config.load(tmp_path)


@pytest.mark.parametrize("content", [b"name: \xff\xfe\n", b"\xef\xbb\xbf\xff"])
def test_load_refuses_text_that_isnt_utf8(tmp_path: Path, content: bytes) -> None:
    write(tmp_path, {"lantern.yaml": content})
    with pytest.raises(config.ConfigError, match="isn't UTF-8 text"):
        config.load(tmp_path)


def test_load_missing_and_bad_yaml(tmp_path: Path) -> None:
    with pytest.raises(config.ConfigError, match="lantern init"):
        config.load(tmp_path)
    write(tmp_path, {"lantern.yaml": "a: ["})
    with pytest.raises(config.ConfigError, match="isn't valid YAML"):
        config.load(tmp_path)


def test_find_project_dir_walks_up(tmp_path: Path) -> None:
    write(tmp_path, {"lantern.yaml": VALID, "docs/learn/deep/a.md": ""})
    assert config.find_project_dir(tmp_path / "docs/learn/deep") == tmp_path
    with pytest.raises(config.ConfigError, match="lantern init"):
        config.find_project_dir(tmp_path.parent)


def test_project_files_include_exclude_and_symlinks(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "lantern.yaml": VALID,
            "docs/learn/a.md": "",
            "docs/learn/fetching/b.md": "",
            "docs/learn/scratch/c.md": "",
            "docs/learn/assets/x.png": b"png",
            "docs/learn/notes.txt": "",
            "docs/learn/deep/.git/x.md": "",
            "docs/other.md": "",
        },
    )
    (tmp_path / "docs/learn/link.md").symlink_to(tmp_path / "docs/other.md")
    (tmp_path / "docs/learn/linked-dir").symlink_to(tmp_path / "docs", target_is_directory=True)
    files = config.project_files(config.load(tmp_path))
    assert sorted(map(str, files)) == [
        "orbit/a.md",
        "orbit/assets/x.png",
        "orbit/fetching/b.md",
        "orbit/link.md",
    ]
    assert files[PurePosixPath("orbit/a.md")] == tmp_path / "docs/learn/a.md"
