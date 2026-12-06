"""Publishing a project into the notes repo, and taking one out (DESIGN.md §3.3, §3.6).

Each attempt works in the locked scratch clone: refresh it, check who owns the project's folder,
make the folder match the project, check the whole space, then commit and push. A push refused
because the other machine pushed first starts the attempt again; the project is the source, so
nothing is lost. Nothing here talks to the forge: the caller asks about threads on removed notes.
"""

import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from lantern import scratch, space
from lantern.check import Finding, KitManifest, Severity, check, error_count, folder_tree, overlay_tree
from lantern.config import ProjectConfig
from lantern.git_repo import Changes, Clone, PushRejectedError

MAX_ATTEMPTS = 3
"""Pushes tried before giving up when the other machine keeps pushing first."""


class PublishError(Exception):
    """Publishing can't go ahead; the message says why and what to do."""


@dataclass(frozen=True)
class Outcome:
    """What a publish or unpublish did.

    Attributes:
        findings: What the checker found. With an error among them nothing was committed: the
            project's own findings when it fails alone, otherwise every error in the space plus the
            project's own warnings. Without an error, only the project's warnings.
        changes: What changed in the notes repo, by path in the space (empty when nothing would).
        commit: The pushed commit, or None when nothing was pushed (a dry run, no change, or an error).
    """

    findings: list[Finding] = field(default_factory=list)
    changes: Changes = field(default_factory=Changes)
    commit: str | None = None

    @property
    def failed(self) -> bool:
        """True when the checker found an error, so nothing was committed."""
        return error_count(self.findings) > 0


def publish(
    project: ProjectConfig,
    files: Mapping[PurePosixPath, Path],
    clone: Clone,
    manifest: KitManifest,
    *,
    source: str,
    subject: str | None = None,
    dry_run: bool = False,
    takeover: bool = False,
) -> Outcome:
    """Publish a project: check it, copy it into the notes repo, check the space, commit and push.

    Args:
        project: The project's config.
        files: Its files by path in the space, as ``config.project_files`` lists them.
        clone: The scratch clone.
        manifest: The kit's contract, for the checker.
        source: The project's commit, or ``space.UNCOMMITTED_SOURCE``, for the commit's trailer.
        subject: The commit's first line, instead of the counts.
        dry_run: Stop before committing.
        takeover: Take the folder even when another project owns it.

    Returns:
        What happened.

    Raises:
        PublishError: Another project owns the folder, or the other machine kept pushing first.
        AuthError: GitHub refused the token.
        GitError: The notes repo can't be reached.
        ScratchError: The scratch clone is busy, the repo has no main branch yet, or the space's meta file is
            missing, bad or newer than this Lantern.
    """
    alone = check(overlay_tree(None, project.name, files), list(files), manifest)
    if error_count(alone):
        return Outcome(findings=alone)
    info = space.ProjectInfo(project.project_id, project.title, project.summary)

    def change(top: Path) -> None:
        _check_owner(top, project.name, project.project_id, takeover=takeover)
        _sync(top / project.name, files, project.name, info)

    return _attempt(clone, manifest, project.name, change, subject, source, dry_run=dry_run)


def unpublish(name: str, project_id: str, clone: Clone, manifest: KitManifest, *, source: str) -> Outcome:
    """Remove a project's folder from the notes repo, after the same ownership check as publish.

    Args:
        name: The folder to remove.
        project_id: The id of the project asking; it must own the folder.
        clone: The scratch clone.
        manifest: The kit's contract, for the checker.
        source: The project's commit, or ``space.UNCOMMITTED_SOURCE``, for the commit's trailer.

    Returns:
        What happened. An error finding means the space fails its check without the folder: usually
        another project links into it, but an error anywhere in the space blocks the removal.

    Raises:
        PublishError: The name isn't a project's, the folder isn't there or has no owner file,
            another project owns it, or the other machine kept pushing first.
        AuthError: GitHub refused the token.
        GitError: The notes repo can't be reached.
        ScratchError: The scratch clone is busy, the repo has no main branch yet, or the space's meta file is
            missing, bad or newer than this Lantern.
    """
    if (problem := space.name_problem(name)) is not None:
        raise PublishError(f"'{name}' isn't a project name: {problem}")

    def change(top: Path) -> None:
        if not (top / name).is_dir():
            raise PublishError(f"'{name}' isn't published: there is no {name}/ in the notes repo")
        if not (top / name / space.PROJECT_FILE).is_file():
            raise PublishError(
                f"{name}/ has no {space.PROJECT_FILE}, so no project owns it: remove it in the notes repo by hand"
            )
        _check_owner(top, name, project_id, takeover=False)
        shutil.rmtree(top / name)

    return _attempt(clone, manifest, name, change, f"{name}: unpublished", source, dry_run=False)


def _attempt(
    clone: Clone,
    manifest: KitManifest,
    name: str,
    change: Callable[[Path], None],
    subject: str | None,
    source: str,
    *,
    dry_run: bool,
) -> Outcome:
    for _ in range(MAX_ATTEMPTS):
        with scratch.locked(clone.path):
            scratch.refresh(clone)
            change(clone.path)
            changes = clone.stage_all()
            tree = folder_tree(clone.path)
            found = check(tree, tree.paths(), manifest)
            mine = [finding for finding in found if space.project_of(finding.path) == name]
            if error_count(found):
                shown = [f for f in found if f.severity is Severity.ERROR or space.project_of(f.path) == name]
                return Outcome(findings=shown, changes=changes)
            if not changes or dry_run:
                return Outcome(findings=mine, changes=changes)
            subject_line = (subject or "").strip() or _counts(name, changes)
            commit = clone.commit(space.commit_message(subject_line, name, source))
            try:
                clone.push()
            except PushRejectedError:
                continue
            return Outcome(findings=mine, changes=changes, commit=commit)
    raise PublishError(
        f"the notes repo changed during each of {MAX_ATTEMPTS} tries (another machine publishing?): run it again"
    )


def _counts(name: str, changes: Changes) -> str:
    parts = [f"{len(paths)} {word}" for word, paths in changes.by_kind() if paths]
    return f"{name}: {', '.join(parts)}"


def _check_owner(top: Path, name: str, project_id: str, *, takeover: bool) -> None:
    owner_file = top / name / space.PROJECT_FILE
    if takeover or not owner_file.exists():
        return
    try:
        owner = space.read_project_file(owner_file.read_text(encoding="utf-8")).project_id
    except (OSError, UnicodeDecodeError, ValueError) as problem:
        raise PublishError(
            f"{name}/{space.PROJECT_FILE} can't be read ({problem}), so its owner is unknown: "
            "if the folder is this project's, run `lantern publish --takeover` yourself"
        ) from None
    if owner != project_id:
        raise PublishError(
            f"'{name}' belongs to another project (project_id {owner}): choose another name in lantern.yaml, "
            "or, if the folder really is this project's, run `lantern publish --takeover` yourself"
        )


def _sync(folder: Path, files: Mapping[PurePosixPath, Path], name: str, info: space.ProjectInfo) -> None:
    """Make ``folder`` hold exactly the project's files and its ``.lantern.json``."""
    wanted = {path.relative_to(name): source for path, source in files.items()}
    owner_file = PurePosixPath(space.PROJECT_FILE)
    if folder.exists():
        for relative, existing in space.list_files(folder).items():
            if relative not in wanted and relative != owner_file:
                existing.unlink()
        for parent, dirs, _ in folder.walk(top_down=False):
            for entry in dirs:
                if not (parent / entry).is_symlink() and not any((parent / entry).iterdir()):
                    (parent / entry).rmdir()
    for relative, source in wanted.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        content = source.read_bytes()
        if not target.is_file() or target.read_bytes() != content:
            target.write_bytes(content)
    (folder / owner_file).write_text(space.write_project_file(info), encoding="utf-8")
