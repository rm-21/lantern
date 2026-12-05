"""File rules: types, places, names, sizes, encodings, symbolic links and clashes."""

from pathlib import Path

from helpers import Run, note, rules, write

from lantern import space
from lantern.check import Severity, check, folder_tree, load_manifest


def test_types_places_and_names(run: Run) -> None:
    files = {
        "orbit/a.md": note(),
        "orbit/notes.txt": "x",
        "orbit/fetching/chart.png": b"png",
        "orbit/assets/readme.md": note(note_id="000000001A"),
        "orbit/Big Note.md": note(note_id="000000002A"),
        "orbit/Fetching/b.md": note(note_id="000000003A"),
        "orbit/assets/My Chart.png": b"png",
        "orbit/.lantern.json": "{}",
        "loose.md": "x",
        ".lantern/meta.yaml": "format: 1\n",
    }
    found = run(files)
    assert rules(found) == [
        ("loose.md", None, "top-level"),
        ("orbit/Big Note.md", None, "file-name"),
        ("orbit/Fetching/b.md", None, "file-name"),
        ("orbit/assets/My Chart.png", None, "file-name"),
        ("orbit/assets/readme.md", None, "file-place"),
        ("orbit/fetching/chart.png", None, "file-place"),
        ("orbit/notes.txt", None, "file-type"),
    ]
    assert next(finding for finding in found if finding.rule == "top-level").severity is Severity.WARNING


def test_sizes(run: Run) -> None:
    big = b"x" * (space.MAX_FILE_BYTES + 1)
    files = {f"orbit/assets/d{index}.csv": big for index in range(21)}
    assert sorted({rule for _, _, rule in rules(run(files))}) == ["file-size", "project-size"]


def test_encoding(run: Run) -> None:
    assert rules(run({"orbit/a.md": b"---\n\xff\xfe\n"})) == [("orbit/a.md", None, "file-encoding")]


def test_byte_order_mark_is_named(run: Run) -> None:
    found = run({"orbit/a.md": "\ufeff" + note()})
    assert ("orbit/a.md", None, "file-encoding") in rules(found)
    assert any("byte-order mark" in finding.message for finding in found)


def test_symlinks_are_refused_not_followed(tmp_path: Path) -> None:
    top = write(tmp_path, {"orbit/a.md": note(), "secret.txt": "ghp_" + "A" * 36})
    (top / "orbit/link.md").symlink_to(top / "secret.txt")
    (top / "orbit/dir").symlink_to(top, target_is_directory=True)
    tree = folder_tree(top)
    found = check(tree, [path for path in tree.paths() if str(path).startswith("orbit/")], load_manifest())
    assert rules(found) == [("orbit/dir", None, "symlink"), ("orbit/link.md", None, "symlink")]


def test_case_clash(tmp_path: Path) -> None:
    top = write(tmp_path, {"orbit/rate.md": note()})
    try:
        (top / "orbit/Rate.md").write_text(note(note_id="000000001A"), encoding="utf-8")
    except OSError:  # a case-insensitive filesystem can't hold both
        return
    tree = folder_tree(top)
    found = check(tree, tree.paths(), load_manifest())
    assert ("orbit/rate.md", None, "case-clash") in rules(found)


def test_url_clashes(run: Run) -> None:
    files = {
        "orbit/a.md": note(),
        "orbit/a/index.md": note(note_id="000000001A"),
        "orbit/b.md": note(note_id="000000002A"),
        "orbit/b/c.md": note(note_id="000000003A"),
        "orbit/d/index.md": note(note_id="000000004A"),
    }
    assert rules(run(files)) == [
        ("orbit/a.md", None, "url-clash"),
        ("orbit/a/index.md", None, "url-clash"),
        ("orbit/b.md", None, "url-clash"),
    ]
    assert rules(run(files, scope=["orbit/d/index.md"])) == []
