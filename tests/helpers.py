import json
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath

import pytest

from lantern.check import Finding, check, folder_tree, load_manifest

NOTE_ID = "01JF3K8V2M"

type Files = Mapping[str, str | bytes]
type Run = Callable[..., list[Finding]]


def note(body: str = "Some text.\n", *, note_id: str = NOTE_ID, title: str = "A note", extra: str = "") -> str:
    """A note with valid front matter and the given body."""
    return f"---\nid: {note_id}\ntitle: {title}\nsummary: What it is.\n{extra}---\n{body}"


def project_file(title: str) -> str:
    """A project's ``.lantern.json``, as ``publish`` writes it."""
    return json.dumps({"project_id": "P000000001", "title": title, "summary": f"{title} notes."})


def write(top: Path, files: Files) -> Path:
    for name, content in files.items():
        path = top / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return top


@pytest.fixture
def run(tmp_path: Path) -> Run:
    """Write files into a space folder and check them; ``scope`` defaults to every file."""

    def run_check(files: Files, scope: list[str] | None = None) -> list[Finding]:
        top = write(tmp_path / "space", files)
        tree = folder_tree(top)
        paths = tree.paths() if scope is None else [PurePosixPath(path) for path in scope]
        return check(tree, paths, load_manifest())

    return run_check


def rules(findings: list[Finding]) -> list[tuple[str, int | None, str]]:
    return [(str(finding.path), finding.line, finding.rule) for finding in findings]
