"""The notes repo's clone for the site build: fetching, exporting a commit exactly, and file dates (DESIGN.md §10.5)."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest
from helpers import clone_at, git, head_of, push_from_elsewhere, write

from lantern import git_repo
from lantern.git_repo import Clone, GitError

LF_TEXT = b"line one\nline two\n$Id$\n"


def cloned(tmp_path: Path, remote: Path) -> Clone:
    clone = clone_at(tmp_path / "repo", str(remote))
    clone.clone()
    return clone


def test_fetch_returns_the_new_head_and_remote_head_the_fetched_one(tmp_path: Path, remote: Path) -> None:
    clone = cloned(tmp_path, remote)
    first = clone.remote_head()
    assert first == head_of(remote)
    push_from_elsewhere(remote, tmp_path, {"orbit/a.md": "x\n"})
    assert clone.remote_head() == first  # nothing fetched yet
    head = clone.fetch()
    assert head == head_of(remote) != first
    assert clone.remote_head() == head


def test_remote_head_fails_in_a_clone_that_never_fetched(tmp_path: Path, git_home: Path) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    git(folder, "init", "--quiet")
    with pytest.raises(GitError):
        clone_at(folder, "unused").remote_head()


def test_an_export_writes_the_committed_bytes_whatever_the_attributes_say(tmp_path: Path, remote: Path) -> None:
    hostile = "* text eol=crlf ident\n*.md crlf filter=evil\n"
    push_from_elsewhere(remote, tmp_path, {"orbit/a.md": LF_TEXT, "orbit/b.csv": LF_TEXT})
    push_from_elsewhere(remote, tmp_path, {".gitattributes": hostile})
    clone = cloned(tmp_path, remote)
    git(clone.path, "config", "filter.evil.smudge", "tr a-z A-Z")  # a filter the attributes would run
    target = tmp_path / "export"
    clone.export(clone.remote_head(), target)
    assert (target / "orbit/a.md").read_bytes() == LF_TEXT
    assert (target / "orbit/b.csv").read_bytes() == LF_TEXT
    assert (target / ".lantern/meta.yaml").is_file()
    assert not (target / ".git").exists()


def test_an_export_takes_the_commit_it_is_given_not_the_fetched_head(tmp_path: Path, remote: Path) -> None:
    clone = cloned(tmp_path, remote)
    old = clone.remote_head()
    push_from_elsewhere(remote, tmp_path, {"orbit/a.md": "new\n"})
    clone.fetch()
    target = tmp_path / "export"
    clone.export(old, target)
    assert not (target / "orbit").exists()


@pytest.mark.parametrize(("mode", "what"), [("120000", "a symbolic link"), ("160000", "a submodule")])
def test_an_export_refuses_links_and_submodules_before_writing_anything(
    tmp_path: Path, remote: Path, mode: str, what: str
) -> None:
    clone = cloned(tmp_path, remote)
    work = tmp_path / "other-machine"
    git(tmp_path, "clone", "--quiet", str(remote), str(work))
    write(work, {"orbit/a.md": "fine\n"})
    head = git(work, "rev-parse", "HEAD").strip()
    target = head if mode == "160000" else git(work, "hash-object", "-w", "orbit/a.md").strip()
    git(work, "add", "orbit/a.md")
    git(work, "update-index", "--add", "--cacheinfo", f"{mode},{target},orbit/bad")
    git(work, "commit", "--quiet", "-m", "bad entry")
    git(work, "push", "--quiet")
    out = tmp_path / "export"
    with pytest.raises(GitError, match=rf"orbit/bad is {what}, which the site doesn't publish"):
        clone.export(clone.fetch(), out)
    assert not out.exists() or not any(out.rglob("*"))


def test_an_export_refuses_a_path_that_climbs_out(tmp_path: Path, remote: Path) -> None:
    clone = cloned(tmp_path, remote)
    work = tmp_path / "other-machine"
    git(tmp_path, "clone", "--quiet", str(remote), str(work))
    blob = git(work, "hash-object", "-w", "--", ".lantern/meta.yaml").strip()
    tree = subprocess.run(
        ["git", "mktree"],  # noqa: S607 - git from PATH, as the tests run it
        cwd=work,
        input=f"100644 blob {blob}\t..\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    commit = git(work, "commit-tree", tree, "-p", "HEAD", "-m", "climb out").strip()
    git(work, "push", "--quiet", "origin", f"{commit}:refs/heads/main")
    out = tmp_path / "export"
    with pytest.raises(GitError, match=r"invalid path '\.\.'"):
        clone.export(clone.fetch(), out)
    assert not out.exists()


def test_file_dates_give_each_files_newest_commit(
    tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    git(tmp_path, "clone", "--quiet", str(remote), str(work))
    for when, files in [
        ("2026-11-01T10:00:00Z", {"orbit/a b.md": "1\n", "orbit/c.md": "1\n", "orbit/gone.md": "1\n"}),
        ("2026-11-02T10:00:00Z", {"orbit/c.md": "2\n"}),
    ]:
        write(work, files)
        git(work, "add", "--all")
        monkeypatch.setenv("GIT_COMMITTER_DATE", when)
        git(work, "commit", "--quiet", "-m", when)
    (work / "orbit/gone.md").unlink()
    git(work, "commit", "--quiet", "--all", "-m", "remove")
    git(work, "push", "--quiet")
    clone = cloned(tmp_path, remote)
    dates = clone.file_dates(clone.remote_head())
    assert dates[PurePosixPath("orbit/a b.md")] == datetime(2026, 11, 1, 10, tzinfo=UTC)
    assert dates[PurePosixPath("orbit/c.md")] == datetime(2026, 11, 2, 10, tzinfo=UTC)
    assert dates[PurePosixPath("orbit/gone.md")] == datetime(2026, 11, 2, 10, tzinfo=UTC)  # its removal
    assert PurePosixPath(".lantern/meta.yaml") in dates


def test_a_git_command_that_hangs_is_stopped(tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clone = cloned(tmp_path, remote)

    def hang(*args: object, **kwargs: object) -> None:
        assert kwargs["timeout"] == git_repo.GIT_LIMIT_SECONDS
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(git_repo.subprocess, "run", hang)
    with pytest.raises(GitError, match=rf"git remote took over {git_repo.GIT_LIMIT_SECONDS:.0f} s and was stopped"):
        clone.fetch()


def test_a_clone_given_a_relative_folder_works_from_anywhere(
    tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    clone = clone_at(Path("data/repo"), str(remote))
    clone.clone()
    assert clone.fetch() == head_of(remote)
    clone.export(clone.remote_head(), Path("data/export"))
    assert (tmp_path / "data/export/.lantern/meta.yaml").is_file()


def test_a_failure_names_the_git_command_not_its_options(
    tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = cloned(tmp_path, remote)
    with pytest.raises(GitError, match=r"^git checkout-index failed: "):
        clone.git("-c", "core.autocrlf=false", "checkout-index", "--no-such-option")
