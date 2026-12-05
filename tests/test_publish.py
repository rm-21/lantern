"""Publishing against a local bare repo: first publish, removals, ownership, races, ignored files (DESIGN.md §13)."""

import json
import os
import re
from pathlib import Path

import pytest
from helpers import git, note, project_file, push_from_elsewhere, write

from lantern import config, space
from lantern.check import load_manifest
from lantern.git_repo import Clone, GitError
from lantern.publish import MAX_ATTEMPTS, Outcome, PublishError, publish, unpublish

CONFIG = """\
version: 1
project_id: 7Q2MX9KD4T
name: orbit
title: Orbit
summary: Trading research.
include: ["**/*.md", "assets/**"]
"""
OTHER_ID = "8R3NY0ME5V"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return write(
        tmp_path / "project",
        {
            "lantern.yaml": CONFIG,
            "index.md": note("See [limits](fetching/limits.md).\n", note_id="A000000001", title="Orbit"),
            "fetching/limits.md": note("![chart](../assets/c.png)\n", note_id="A000000002", title="Limits"),
            "assets/c.png": b"\x89PNG",
        },
    )


@pytest.fixture
def clone(tmp_path: Path, remote: Path) -> Clone:
    return Clone(tmp_path / "scratch", str(remote), None, os.environ)


def run(
    project: Path, clone: Clone, *, subject: str | None = None, dry_run: bool = False, takeover: bool = False
) -> Outcome:
    loaded = config.load(project)
    files = config.project_files(loaded)
    manifest = load_manifest()
    return publish(loaded, files, clone, manifest, source="abc123", subject=subject, dry_run=dry_run, takeover=takeover)


def remote_files(remote: Path, tmp_path: Path) -> dict[str, str]:
    view = tmp_path / "view"
    if view.exists():
        git(view, "pull", "--quiet")
    else:
        git(tmp_path, "clone", "--quiet", str(remote), str(view))
    return {str(path): file.read_bytes().decode("utf-8", "replace") for path, file in space.list_files(view).items()}


def test_first_publish_copies_the_project_and_its_owner_file(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    outcome = run(project, clone)
    assert outcome.commit is not None
    assert not outcome.failed
    assert sorted(map(str, outcome.changes.added)) == [
        "orbit/.lantern.json",
        "orbit/assets/c.png",
        "orbit/fetching/limits.md",
        "orbit/index.md",
    ]
    files = remote_files(remote, tmp_path)
    assert json.loads(files["orbit/.lantern.json"]) == {
        "project_id": "7Q2MX9KD4T",
        "title": "Orbit",
        "summary": "Trading research.",
    }
    assert "lantern.yaml" not in str(files)
    message = git(remote, "log", "-1", "--format=%B", "main")
    assert message == "orbit: 4 added\n\nLantern-Project: orbit\nLantern-Source: abc123\n\n"


def test_publishing_again_unchanged_does_nothing(project: Path, clone: Clone, remote: Path) -> None:
    run(project, clone)
    head = git(remote, "rev-parse", "main")
    outcome = run(project, clone)
    assert (outcome.changes.added, outcome.commit) == ((), None)
    assert git(remote, "rev-parse", "main") == head


def test_removed_and_changed_files_follow_the_project(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    run(project, clone)
    (project / "fetching/limits.md").unlink()
    (project / "assets/c.png").unlink()
    write(project, {"index.md": note("Changed.\n", note_id="A000000001", title="Orbit"), "new.md": note()})
    outcome = run(project, clone)
    assert [str(path) for path in outcome.changes.removed] == ["orbit/assets/c.png", "orbit/fetching/limits.md"]
    assert [str(path) for path in outcome.changes.changed] == ["orbit/index.md"]
    assert set(remote_files(remote, tmp_path)) == {
        ".lantern/meta.yaml",
        "orbit/.lantern.json",
        "orbit/index.md",
        "orbit/new.md",
    }
    assert not (clone.path / "orbit/fetching").exists()
    assert git(remote, "log", "-1", "--format=%s", "main") == "orbit: 1 changed, 1 added, 2 removed\n"


def test_a_dry_run_pushes_nothing(project: Path, clone: Clone, remote: Path) -> None:
    head = git(remote, "rev-parse", "main")
    outcome = run(project, clone, dry_run=True)
    assert len(outcome.changes.added) == 4
    assert outcome.commit is None
    assert git(remote, "rev-parse", "main") == head


def test_errors_in_the_project_stop_before_the_clone(project: Path, clone: Clone) -> None:
    write(project, {"bad.md": "no front matter\n"})
    outcome = run(project, clone)
    assert outcome.failed
    assert {finding.rule for finding in outcome.findings} == {"front-matter"}
    assert not clone.path.exists()


def test_a_folder_another_project_owns_is_refused_unless_taken_over(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    run(project, clone)
    write(project, {"lantern.yaml": CONFIG.replace("7Q2MX9KD4T", OTHER_ID)})
    with pytest.raises(PublishError, match="'orbit' belongs to another project"):
        run(project, clone)
    run(project, clone, takeover=True)
    assert json.loads(remote_files(remote, tmp_path)["orbit/.lantern.json"])["project_id"] == OTHER_ID


@pytest.mark.parametrize("content", ["not json", b"\xff\xfe"])
def test_an_unreadable_owner_file_is_refused(
    project: Path, clone: Clone, remote: Path, tmp_path: Path, content: str | bytes
) -> None:
    push_from_elsewhere(remote, tmp_path, {"orbit/.lantern.json": content})
    with pytest.raises(PublishError, match=r"can't be read .*--takeover"):
        run(project, clone)


def test_removing_a_note_another_project_links_to_is_refused(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    run(project, clone)
    moon = {"moon/.lantern.json": project_file("Moon"), "moon/x.md": note("[l](../orbit/fetching/limits.md)\n")}
    push_from_elsewhere(remote, tmp_path, moon)
    head = git(remote, "rev-parse", "main")
    (project / "fetching/limits.md").unlink()
    write(project, {"index.md": note(note_id="A000000001", title="Orbit")})
    outcome = run(project, clone)
    assert outcome.failed
    assert [(str(finding.path), finding.rule) for finding in outcome.findings] == [("moon/x.md", "link")]
    assert git(remote, "rev-parse", "main") == head


def test_a_push_refused_because_the_other_machine_pushed_first_is_redone(
    project: Path, clone: Clone, remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_push = Clone.push
    pushes = iter([{"moon/.lantern.json": project_file("Moon"), "moon/x.md": note()}])

    def push_after_the_other_machine(self: Clone) -> None:
        if (files := next(pushes, None)) is not None:
            push_from_elsewhere(remote, tmp_path, files)
        real_push(self)

    monkeypatch.setattr(Clone, "push", push_after_the_other_machine)
    outcome = run(project, clone)
    assert outcome.commit == git(remote, "rev-parse", "main").strip()
    assert {"moon/x.md", "orbit/index.md"} <= set(remote_files(remote, tmp_path))


def test_giving_up_after_the_other_machine_wins_every_time(
    project: Path, clone: Clone, remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_push = Clone.push
    count = iter(range(MAX_ATTEMPTS + 1))

    def other_machine_always_first(self: Clone) -> None:
        push_from_elsewhere(remote, tmp_path, {"moon/.lantern.json": project_file(f"Moon {next(count)}")})
        real_push(self)

    monkeypatch.setattr(Clone, "push", other_machine_always_first)
    with pytest.raises(PublishError, match=f"each of {MAX_ATTEMPTS} tries"):
        run(project, clone)
    assert "orbit/index.md" not in remote_files(remote, tmp_path)


def test_files_the_notes_repo_ignores_are_still_published(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    push_from_elsewhere(remote, tmp_path, {".gitignore": "*.png\n"})
    outcome = run(project, clone)
    assert "orbit/assets/c.png" in map(str, outcome.changes.added)
    assert "orbit/assets/c.png" in remote_files(remote, tmp_path)


def test_a_push_the_remote_refuses_is_not_retried(
    project: Path, clone: Clone, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = write(remote, {"hooks/pre-receive": "#!/bin/sh\nexit 1\n"}) / "hooks/pre-receive"
    hook.chmod(0o755)
    pushes: list[None] = []
    real_push = Clone.push

    def counted(self: Clone) -> None:
        pushes.append(None)
        real_push(self)

    monkeypatch.setattr(Clone, "push", counted)
    with pytest.raises(GitError, match="pre-receive hook declined"):
        run(project, clone)
    assert len(pushes) == 1


def test_an_unreachable_repo_is_an_error(project: Path, tmp_path: Path, git_home: Path) -> None:
    clone = Clone(tmp_path / "scratch", str(tmp_path / "missing.git"), None, os.environ)
    with pytest.raises(GitError, match="git clone failed"):
        run(project, clone)


def test_unpublish_removes_the_folder_after_the_ownership_check(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    run(project, clone)
    with pytest.raises(PublishError, match="belongs to another project"):
        unpublish("orbit", OTHER_ID, clone, load_manifest(), source="abc123")
    with pytest.raises(PublishError, match="'moon' isn't published"):
        unpublish("moon", "7Q2MX9KD4T", clone, load_manifest(), source="abc123")
    outcome = unpublish("orbit", "7Q2MX9KD4T", clone, load_manifest(), source="abc123")
    assert len(outcome.changes.removed) == 4
    assert set(remote_files(remote, tmp_path)) == {".lantern/meta.yaml"}
    assert git(remote, "log", "-1", "--format=%s", "main") == "orbit: unpublished\n"


@pytest.mark.parametrize("name", ["..", ".git", ".lantern", "assets", "Orbit", "a/b"])
def test_unpublish_refuses_a_name_that_isnt_a_project(project: Path, clone: Clone, name: str) -> None:
    run(project, clone)
    with pytest.raises(PublishError, match=f"'{re.escape(name)}' isn't a project name"):
        unpublish(name, "7Q2MX9KD4T", clone, load_manifest(), source="abc123")
    assert (clone.path / ".git").is_dir()
    assert (clone.path / space.META_FILE).is_file()


def test_unpublish_refuses_a_folder_with_no_owner_file(clone: Clone, remote: Path, tmp_path: Path) -> None:
    push_from_elsewhere(remote, tmp_path, {"moon/x.md": note()})
    with pytest.raises(PublishError, match=r"has no \.lantern\.json"):
        unpublish("moon", "7Q2MX9KD4T", clone, load_manifest(), source="abc123")


def test_unpublish_is_refused_while_another_project_links_into_the_folder(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    run(project, clone)
    push_from_elsewhere(
        remote,
        tmp_path,
        {"moon/.lantern.json": project_file("Moon"), "moon/x.md": note("[l](../orbit/index.md)\n")},
    )
    head = git(remote, "rev-parse", "main")
    outcome = unpublish("orbit", "7Q2MX9KD4T", clone, load_manifest(), source="abc123")
    assert outcome.failed
    assert [(str(finding.path), finding.rule) for finding in outcome.findings] == [("moon/x.md", "link")]
    assert git(remote, "rev-parse", "main") == head


def test_a_publish_shows_its_own_findings_and_errors_anywhere_but_not_other_warnings(
    project: Path, clone: Clone, remote: Path, tmp_path: Path
) -> None:
    others = {"stray.md": "x\n", "moon/.lantern.json": project_file("Moon"), "moon/x.md": note("Host 10.0.0.1.\n")}
    push_from_elsewhere(remote, tmp_path, others)
    write(project, {"index.md": note("Host 10.0.0.2.\n", note_id="A000000001", title="Orbit")})
    outcome = run(project, clone)
    assert outcome.commit is not None
    assert [(str(finding.path), finding.rule) for finding in outcome.findings] == [("orbit/index.md", "private-ip")]

    push_from_elsewhere(remote, tmp_path, {"moon/y.md": note("[gone](missing.md)\n", note_id="B000000001")})
    write(project, {"index.md": note("Host 10.0.0.3.\n", note_id="A000000001", title="Orbit")})
    outcome = run(project, clone)
    assert outcome.failed
    shown = sorted((str(finding.path), finding.rule) for finding in outcome.findings)
    assert shown == [("moon/y.md", "link"), ("orbit/index.md", "private-ip")]


def test_a_blank_subject_falls_back_to_the_counts(project: Path, clone: Clone, remote: Path) -> None:
    run(project, clone, subject="  ")
    assert git(remote, "log", "-1", "--format=%s", "main") == "orbit: 4 added\n"
