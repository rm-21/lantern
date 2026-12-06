"""The scratch clone: its lock, refreshing it, making it again, and refusing a space it can't read (DESIGN.md §3.3)."""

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
