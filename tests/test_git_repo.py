"""Git: the version check, the protocols a clone may use, and what a project's own repo has committed."""

import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from helpers import clone_at, commit_publish, git, write

from lantern import auth, git_repo
from lantern.git_repo import GitError


def fake_git(folder: Path, version: str) -> str:
    """A PATH holding only a ``git`` that prints a version."""
    script = write(folder, {"git": f"#!/bin/sh\necho 'git version {version}'\n"}) / "git"
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(folder)


def test_an_old_or_missing_git_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", fake_git(tmp_path / "new", "2.31.0"))
    git_repo.check_git_version()
    monkeypatch.setenv("PATH", fake_git(tmp_path / "old", "2.30.9"))
    with pytest.raises(GitError, match=r"git version 2\.30\.9 is too old"):
        git_repo.check_git_version()
    monkeypatch.setenv("PATH", fake_git(tmp_path / "odd", "unknown"))
    with pytest.raises(GitError, match="can't tell which git this is"):
        git_repo.check_git_version()
    broken = write(tmp_path / "broken", {"git": "#!/bin/sh\nexit 1\n"}) / "git"
    broken.chmod(broken.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(broken.parent))
    with pytest.raises(GitError, match="git isn't installed or doesn't run"):
        git_repo.check_git_version()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(GitError, match="git isn't installed"):
        git_repo.check_git_version()


def test_the_source_commit_is_head_only_when_the_folder_is_clean(tmp_path: Path, git_home: Path) -> None:
    repo = write(tmp_path / "repo", {"docs/a.md": "a\n"})
    assert git_repo.source_commit(repo / "docs") is None  # not a repo yet
    git(repo, "init", "--quiet")
    assert git_repo.source_commit(repo / "docs") is None  # no commit yet
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", "start")
    assert git_repo.source_commit(repo / "docs") == git(repo, "rev-parse", "HEAD").strip()
    write(repo, {"other.md": "elsewhere\n"})
    assert git_repo.source_commit(repo / "docs") is not None  # changes outside the folder don't count
    write(repo, {"docs/b.md": "new\n"})
    assert git_repo.source_commit(repo / "docs") is None


@pytest.mark.parametrize(
    ("said", "hinted"), [("Write access to repository not granted", True), ("Authentication failed", False)]
)
def test_a_token_that_cant_see_the_repo_is_told_to_check_its_repository_access(
    tmp_path: Path, git_home: Path, said: str, hinted: bool
) -> None:
    # git repeats the missing repo's path in its error, so it reads as GitHub's refusal would
    clone = git_repo.Clone(tmp_path / "clone", str(tmp_path / said), None, {})
    with pytest.raises(auth.AuthError) as refused:
        clone.clone()
    assert (git_repo.REPO_ACCESS_FIX in str(refused.value)) == hinted
    assert (git_repo.REPO_ACCESS_FIX in refused.value.said) == hinted  # what the service reports


def test_a_projects_publishes_are_read_from_their_trailers(tmp_path: Path, remote: Path) -> None:
    work = tmp_path / "work"
    git(tmp_path, "clone", "--quiet", str(remote), str(work))
    when = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    write(work, {"orbit/e.md": "e"})
    commit = commit_publish(work, "orbit", when)
    write(work, {"atlas/f.md": "f"})
    commit_publish(work, "atlas")
    clone = clone_at(tmp_path / "scratch", str(remote))
    clone.clone()
    [newest, *_] = clone.publishes("orbit")
    assert (newest.commit, newest.committed_at, newest.source) == (commit, when, "f" * 40)
    assert all(publish.commit != commit for publish in clone.publishes("atlas"))
    assert clone.publishes("nobody") == []


def test_git_reaches_the_remote_only_by_its_urls_own_protocol(tmp_path: Path, remote: Path) -> None:
    https = clone_at(tmp_path / "https", "https://127.0.0.1:9/notes.git")  # nothing answers there
    with pytest.raises(GitError) as raised:
        https.remote_has_branch()
    assert "not allowed" not in str(raised.value)  # https was tried
    with pytest.raises(GitError, match="transport 'file' not allowed"):
        https.git("ls-remote", "--", f"file://{remote}", outside=True)
    assert clone_at(tmp_path / "local", str(remote)).remote_has_branch()  # a local path is reached as a file


@pytest.mark.parametrize(
    ("url", "protocol"),
    [
        ("https://github.com/owner/notes.git", "https"),
        ("HTTPS://github.com/owner/notes.git", "https"),
        ("ssh://git@github.com/owner/notes.git", "ssh"),
        ("git+ssh://git@github.com/owner/notes.git", "ssh"),
        ("SSH+GIT://git@github.com/owner/notes.git", "ssh"),
        ("git@github.com:owner/notes.git", "ssh"),
        ("git://example.com/notes.git", "git"),
        ("file:///srv/notes.git", "file"),
        ("/srv/notes.git", "file"),
        ("./a:b/notes.git", "file"),
    ],
)
def test_a_url_is_reached_by_its_own_protocol(url: str, protocol: str) -> None:
    assert git_repo._protocol(url) == protocol


def test_every_setting_cloning_may_write_passes_the_setup_check(tmp_path: Path, remote: Path) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    clone.clone()
    with (clone.path / ".git/config").open("a") as config:
        config.write(
            "[core]\n\tignorecase = false\n\tprecomposeunicode = false\n\tsymlinks = true\n"
            "[extensions]\n\tobjectformat = sha1\n\trefstorage = files\n"
        )
    listed = git(clone.path, "config", "--file", ".git/config", "--name-only", "--list").split()
    assert {key.lower() for key in git_repo._CLONE_CONFIG} <= set(listed)
    assert clone.setup_problem() is None


def test_a_clone_holds_the_main_branch_and_never_fetches_another(tmp_path: Path, remote: Path) -> None:
    git(remote, "branch", "attachments", git_repo.BRANCH)  # as files attached to threads are kept
    clone = clone_at(tmp_path / "clone", str(remote))
    clone.clone()
    old = clone_at(tmp_path / "old", str(remote))  # a clone made before only main was fetched
    git(tmp_path, "clone", "--quiet", "--branch", git_repo.BRANCH, str(remote), str(old.path))
    git(old.path, "update-ref", "-d", "refs/remotes/origin/attachments")
    git(remote, "branch", "-f", "later", git_repo.BRANCH)
    for each in (clone, old):
        each.fetch()
        branches = git(each.path, "for-each-ref", "--format=%(refname)", "refs/remotes").split()
        assert [name for name in branches if not name.endswith("/HEAD")] == [f"refs/remotes/origin/{git_repo.BRANCH}"]
    assert clone.setup_problem() is None
    assert old.setup_problem() == f"{old.path / '.git' / 'config'} sets remote.origin.fetch, which cloning doesn't"
