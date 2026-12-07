"""The scratch clone: its lock, refreshing it, making it again, refusing a space it can't read (DESIGN.md §3.3), and
refusing what an agent could plant in it (§10.2)."""

import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import clone_at, git, head_of, push_from_elsewhere

from lantern import scratch
from lantern.git_repo import Clone, GitError


def test_the_lock_gives_up_after_its_wait(tmp_path: Path) -> None:
    folder = tmp_path / "scratch"
    with scratch.locked(folder), pytest.raises(scratch.ScratchError, match="another lantern command"):  # noqa: SIM117 - the inner lock must be taken while the outer is held
        with scratch.locked(folder, wait=0):
            pass
    with scratch.locked(folder, wait=0):
        pass  # free again once the holder is done


def test_a_clone_git_cant_reset_is_made_again(tmp_path: Path, remote: Path) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    (clone.path / ".git/HEAD").write_text("not a ref\n")
    scratch.refresh(clone)
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)


def test_refresh_drops_local_commits_and_stray_files(tmp_path: Path, remote: Path) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    (clone.path / "stray.md").write_text("left by a failed run\n")
    (clone.path / "committed.md").write_text("never pushed\n")
    git(clone.path, "add", "committed.md")
    git(clone.path, "commit", "--quiet", "-m", "never pushed")
    scratch.refresh(clone)
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)
    assert not (clone.path / "stray.md").exists()
    assert not (clone.path / "committed.md").exists()


@pytest.mark.parametrize("leftover", ["rebase-merge", "MERGE_HEAD"])
def test_a_clone_an_interrupted_command_left_is_made_again(tmp_path: Path, remote: Path, leftover: str) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    (clone.path / ".git" / leftover).mkdir()  # as a crash in the middle of a rebase or merge leaves it
    scratch.refresh(clone)
    assert not (clone.path / ".git" / leftover).exists()
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        ("format: 2\n", "format 2; this lantern knows up to 1: upgrade lantern"),
        ("format: one\n", r"meta\.yaml must hold 'format: <number>'"),
        (None, r"has no \.lantern/meta\.yaml"),
        (b"\xff\xfe", "isn't UTF-8 text: save it as UTF-8"),
        ("format: [\n", "isn't valid YAML"),
    ],
)
def test_a_space_this_lantern_cant_read_is_refused(
    tmp_path: Path, remote: Path, meta: str | bytes | None, message: str
) -> None:
    push_from_elsewhere(remote, tmp_path, {".lantern/meta.yaml": meta})
    with pytest.raises(scratch.ScratchError, match=message):
        scratch.refresh(clone_at(tmp_path / "scratch", str(remote)))


@pytest.mark.parametrize("branch", [None, "feature/main"], ids=["empty", "only-a-branch-ending-in-main"])
def test_a_notes_repo_without_main_is_refused_with_how_to_start_it(
    tmp_path: Path, git_home: Path, branch: str | None
) -> None:
    empty = tmp_path / "empty.git"
    git(tmp_path, "init", "--quiet", "--bare", str(empty))
    if branch:
        work = tmp_path / "work"
        git(tmp_path, "init", "--quiet", str(work))
        git(work, "commit", "--quiet", "--allow-empty", "-m", "start")
        git(work, "push", "--quiet", str(empty), f"HEAD:refs/heads/{branch}")
    with pytest.raises(scratch.ScratchError, match=r"has no main branch yet.*\.lantern/meta\.yaml with 'format: 1'"):
        scratch.refresh(clone_at(tmp_path / "scratch", str(empty)))


def test_a_failed_clone_of_a_repo_with_main_keeps_gits_error(
    tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Clone) -> None:
        raise GitError("git clone failed: the disk is full")

    monkeypatch.setattr(Clone, "clone", fail)
    with pytest.raises(GitError, match="the disk is full"):
        scratch.refresh(clone_at(tmp_path / "scratch", str(remote)))


def _planted(tmp_path: Path, name: str) -> tuple[Path, str]:
    """A program that leaves a mark when run, and the mark's path."""
    mark = tmp_path / f"{name}-ran"
    program = tmp_path / name
    program.write_text(f"#!/bin/sh\ntouch {mark}\n")
    program.chmod(0o755)
    return mark, str(program)


def _plant(clone: Clone, tmp_path: Path, redirect: str) -> list[Path]:
    """What an agent could leave in the clone: a hook, an fsmonitor command and a redirect; their marks."""
    hook_mark, hook = _planted(tmp_path, "hook")
    monitor_mark, monitor = _planted(tmp_path, "fsmonitor")
    hooks = clone.path / ".git/hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("post-checkout", "reference-transaction", "pre-push"):
        (hooks / name).symlink_to(hook)
    git(clone.path, "config", "core.fsmonitor", monitor)
    git(clone.path, "config", f"url.{redirect}.insteadOf", clone.url)
    return [hook_mark, monitor_mark]


def test_a_clone_with_a_planted_hook_or_setting_is_made_again_and_runs_nothing(tmp_path: Path, remote: Path) -> None:
    decoy = tmp_path / "decoy.git"
    git(tmp_path, "clone", "--quiet", "--bare", str(remote), str(decoy))
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    assert clone.setup_problem() is None  # what cloning makes passes
    marks = _plant(clone, tmp_path, str(decoy))
    assert clone.setup_problem() is not None
    push_from_elsewhere(remote, tmp_path, {"new.md": "pushed elsewhere\n"})
    scratch.refresh(clone)
    assert clone.setup_problem() is None
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)  # from the real remote, not the decoy
    assert not [mark for mark in marks if mark.exists()]


def _hook(git_dir: Path) -> None:
    (git_dir / "hooks").mkdir()
    (git_dir / "hooks/post-merge").write_text("#!/bin/sh\n")


def _append(git_dir: Path, text: str) -> None:
    with (git_dir / "config").open("a") as config:
        config.write(text)


def _git_file(git_dir: Path) -> None:
    """Replace ``.git`` with a ``gitdir:`` file pointing at it, moved elsewhere."""
    copy = git_dir.parent.parent / "elsewhere-git"
    git_dir.rename(copy)
    git_dir.write_text(f"gitdir: {copy}\n")


def _moved_away(git_dir: Path, name: str) -> None:
    """Replace ``.git/<name>`` (or ``.git`` itself, for "") with a link to a copy of it elsewhere."""
    target = git_dir / name if name else git_dir
    copy = git_dir.parent.parent / f"elsewhere-{name or 'git'}"
    target.rename(copy)
    target.symlink_to(copy)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        pytest.param(
            lambda git_dir: _append(git_dir, "[core]\n\tpager = x\n"), "sets core.pager", id="another-setting"
        ),
        pytest.param(
            lambda git_dir: _append(git_dir, '[remote "origin"]\n\tpushurl = x\n'),
            "sets remote.origin.pushurl",
            id="a-push-url",
        ),
        pytest.param(
            lambda git_dir: _append(git_dir, '[remote "origin"]\n\turl = x\n'),
            "sets remote.origin.url",
            id="a-second-url",
        ),
        pytest.param(
            lambda git_dir: _append(git_dir, '[branch "main"]\n\tmerge = refs/heads/x\n'),
            "sets branch.main.merge",
            id="another-merge-branch",
        ),
        pytest.param(
            lambda git_dir: _append(git_dir, '[remote "origin"]\n\tfetch = +refs/heads/*:refs/heads/*\n'),
            "sets remote.origin.fetch",
            id="another-fetch-refspec",
        ),
        pytest.param(
            lambda git_dir: _append(git_dir, '[branch "main"]\n\tremote = elsewhere\n'),
            "sets branch.main.remote",
            id="another-branch-remote",
        ),
        pytest.param(
            lambda git_dir: _append(git_dir, "[core]\n\thooksPath = /elsewhere\n"),
            "sets core.hookspath",
            id="a-hooks-path",
        ),
        pytest.param(lambda git_dir: _append(git_dir, "[[[\n"), "can't be read", id="unreadable-config"),
        pytest.param(lambda git_dir: (git_dir / "config").unlink(), "isn't the folder cloning made", id="no-config"),
        pytest.param(
            lambda git_dir: _moved_away(git_dir, "config"), "isn't the folder cloning made", id="config-a-link"
        ),
        pytest.param(lambda git_dir: _moved_away(git_dir, ""), "isn't the folder cloning made", id="git-dir-a-link"),
        pytest.param(_git_file, "isn't the folder cloning made", id="git-dir-a-file"),
        pytest.param(
            lambda git_dir: (git_dir / "objects/info/alternates").write_text("/elsewhere/objects\n"),
            "another repository",
            id="alternates",
        ),
        pytest.param(
            lambda git_dir: (git_dir / "commondir").write_text("/elsewhere\n"), "another repository", id="commondir"
        ),
        pytest.param(_hook, "a hook", id="a-hook"),
        pytest.param(
            lambda git_dir: (git_dir / "hooks").symlink_to(git_dir.parent.parent), "a hook", id="hooks-a-link"
        ),
    ],
)
def test_anything_cloning_doesnt_make_is_a_setup_problem(
    tmp_path: Path, remote: Path, change: Callable[[Path], object], problem: str
) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    change(clone.path / ".git")
    assert problem in (clone.setup_problem() or "")
    scratch.refresh(clone)
    assert clone.setup_problem() is None  # made again


def test_an_older_clones_sample_hooks_are_not_a_setup_problem(tmp_path: Path, remote: Path) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    (clone.path / ".git/hooks").mkdir()
    (clone.path / ".git/hooks/pre-push.sample").write_text("#!/bin/sh\n")  # git ships these, and never runs them
    assert clone.setup_problem() is None


@pytest.mark.parametrize("is_a_clone", [False, True])
def test_a_clone_folder_that_is_a_link_is_replaced(tmp_path: Path, remote: Path, is_a_clone: bool) -> None:
    elsewhere = clone_at(tmp_path / "elsewhere", str(remote))
    if is_a_clone:  # even a good clone: refresh resets and cleans the folder, so never one a link points at
        scratch.refresh(elsewhere)
    else:
        elsewhere.path.mkdir()
    (tmp_path / "scratch").symlink_to(elsewhere.path)
    clone = clone_at(tmp_path / "scratch", str(remote))
    assert clone.setup_problem() is not None
    scratch.refresh(clone)
    assert not clone.path.is_symlink()
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)


ELSEWHERE = "http://127.0.0.1:9/notes.git"
"""Where a planted redirect points: a protocol git allows by default, and an address nothing answers on."""


def test_git_runs_no_planted_hook_or_fsmonitor_and_follows_no_redirect(tmp_path: Path, remote: Path) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    scratch.refresh(clone)
    marks = _plant(clone, tmp_path, ELSEWHERE)
    (clone.path / "new.md").write_text("published\n")
    clone.stage_all()
    clone.commit("Publish")
    with pytest.raises(GitError, match="transport 'http' not allowed"):
        clone.push()  # only the configured URL's protocol is allowed
    git(clone.path, "config", "--unset-all", f"url.{ELSEWHERE}.insteadOf")
    clone.push()
    clone.reset_to_remote()
    assert head_of(remote) == git(clone.path, "rev-parse", "HEAD").strip()
    assert not [mark for mark in marks if mark.exists()]


def test_a_repository_planted_in_the_folder_holding_the_clone_isnt_read(tmp_path: Path, remote: Path) -> None:
    folder = tmp_path / "cache"
    git(tmp_path, "init", "--quiet", str(folder))  # as ~/.cache/lantern/.git would be
    git(folder, "config", f"url.{ELSEWHERE}.insteadOf", str(remote))
    clone = clone_at(folder / "lantern-notes", str(remote))
    assert clone.remote_has_branch()
    scratch.refresh(clone)
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)


def test_a_repository_planted_above_the_temporary_folder_isnt_read(
    tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "tmp"
    git(tmp_path, "init", "--quiet", str(planted))  # as /tmp/.git would be: anyone can make it
    git(planted, "config", f"url.{ELSEWHERE}.insteadOf", str(remote))
    monkeypatch.setattr(tempfile, "tempdir", str(planted))
    clone = clone_at(tmp_path / "scratch", str(remote))
    assert clone.remote_has_branch()
    scratch.refresh(clone)
    assert git(clone.path, "rev-parse", "HEAD").strip() == head_of(remote)
