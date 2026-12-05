"""The scratch clone: its lock, refreshing it, making it again, and refusing a space it can't read (DESIGN.md §3.3)."""

import os
from pathlib import Path

import pytest
from helpers import git, push_from_elsewhere

from lantern import scratch, space
from lantern.git_repo import Clone


def test_the_lock_gives_up_after_its_wait(tmp_path: Path) -> None:
    folder = tmp_path / "scratch"
    with scratch.locked(folder), pytest.raises(scratch.ScratchError, match="another lantern command"):  # noqa: SIM117 - the inner lock must be taken while the outer is held
        with scratch.locked(folder, wait=0):
            pass
    with scratch.locked(folder, wait=0):
        pass  # free again once the holder is done


def test_a_clone_git_cant_reset_is_made_again(tmp_path: Path, remote: Path) -> None:
    clone = Clone(tmp_path / "scratch", str(remote), None, os.environ)
    scratch.refresh(clone)
    (clone.path / ".git/HEAD").write_text("not a ref\n")
    scratch.refresh(clone)
    assert git(clone.path, "rev-parse", "HEAD") == git(remote, "rev-parse", "main")


def test_refresh_drops_local_commits_and_stray_files(tmp_path: Path, remote: Path) -> None:
    clone = Clone(tmp_path / "scratch", str(remote), None, os.environ)
    scratch.refresh(clone)
    (clone.path / "stray.md").write_text("left by a failed run\n")
    (clone.path / "committed.md").write_text("never pushed\n")
    git(clone.path, "add", "committed.md")
    git(clone.path, "commit", "--quiet", "-m", "never pushed")
    scratch.refresh(clone)
    assert git(clone.path, "rev-parse", "HEAD") == git(remote, "rev-parse", "main")
    assert not (clone.path / "stray.md").exists()
    assert not (clone.path / "committed.md").exists()


def test_a_meta_file_that_cant_be_read_is_refused(tmp_path: Path) -> None:
    (tmp_path / space.META_FILE).mkdir(parents=True)  # a folder where the file goes
    with pytest.raises(scratch.ScratchError, match=r"can't be read \(Is a directory\)"):
        scratch._check_format(tmp_path)  # directly: a clone can't hold a folder at a file's path


@pytest.mark.parametrize("leftover", ["rebase-merge", "MERGE_HEAD"])
def test_a_clone_an_interrupted_command_left_is_made_again(tmp_path: Path, remote: Path, leftover: str) -> None:
    clone = Clone(tmp_path / "scratch", str(remote), None, os.environ)
    scratch.refresh(clone)
    (clone.path / ".git" / leftover).mkdir()  # as a crash in the middle of a rebase or merge leaves it
    scratch.refresh(clone)
    assert not (clone.path / ".git" / leftover).exists()
    assert git(clone.path, "rev-parse", "HEAD") == git(remote, "rev-parse", "main")


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        ("format: 2\n", "format 2; this lantern knows up to 1: upgrade lantern"),
        ("format: one\n", r"meta\.yaml must hold 'format: <number>'"),
        (None, r"has no \.lantern/meta\.yaml"),
        (b"\xff\xfe", "isn't UTF-8 text"),
        ("format: [\n", "isn't valid YAML"),
    ],
)
def test_a_space_this_lantern_cant_read_is_refused(
    tmp_path: Path, remote: Path, meta: str | bytes | None, message: str
) -> None:
    push_from_elsewhere(remote, tmp_path, {".lantern/meta.yaml": meta})
    with pytest.raises(scratch.ScratchError, match=message):
        scratch.refresh(Clone(tmp_path / "scratch", str(remote), None, os.environ))
