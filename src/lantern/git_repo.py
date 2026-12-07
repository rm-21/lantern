"""Git: a clone of the notes repo, and what a project's own repo has committed (DESIGN.md §3, §11).

:class:`Clone` clones, fetches, resets, commits and pushes the notes repo; for the site build it exports
a commit and reads when each file last changed, and it lists a project's publishes. Every command
it runs gets the environment :func:`lantern.auth.git_env` makes, and every message it raises has
the token removed. The functions at the end only read a project's repo, with no token.
"""

import dataclasses
import re
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from lantern import auth, space

GIT_LIMIT_SECONDS = 10 * 60.0
"""How long one git command may run before it is stopped: a remote that stalls never hangs lantern."""
BRANCH = "main"
REMOTE = "origin"
MIN_GIT = (2, 31)
"""The first git that reads ``GIT_CONFIG_COUNT``, which carries the token."""
_MIN_TEXT = ".".join(map(str, MIN_GIT))
_CANT_SEE_REPO = "Write access to repository not granted"
"""GitHub's words, even on a fetch, when a fine-grained token isn't granted the repo at all."""
_REFUSED = re.compile(
    r"Authentication failed|could not read Username|terminal prompts disabled|returned error: 40[13]"
    rf"|Permission to \S+ denied|{re.escape(_CANT_SEE_REPO)}|Invalid username or token"
)
"""What git says when GitHub refuses the token, or none was given."""
REPO_ACCESS_FIX = (
    "if the token is fine-grained, check its Repository access (Only select repositories, with the notes repo "
    "chosen) and that it has Contents permission"
)
"""The likely fix when GitHub says :data:`_CANT_SEE_REPO`: its default grants public repositories only."""

_UNSAFE_MODES = {"120000": "a symbolic link", "160000": "a submodule"}
"""Tree entries an export refuses, by their mode in ``git ls-files --stage``."""
_PLAIN_CHECKOUT = "* -text -eol -crlf -ident -filter -working-tree-encoding\n"
"""Attributes that override the commit's own ``.gitattributes``, so an export writes the bytes committed."""
_COMMIT_MARK = "\x01"
"""Starts each commit's line in :meth:`Clone.file_dates`'s log, which no real file name holds."""

_KIND_OF_STATUS = {"A": "added", "M": "changed", "D": "removed"}
"""The :class:`Changes` field for each status letter ``git diff --name-status`` prints; any other is a change."""


class GitError(Exception):
    """A git command failed; the message holds what git said, with the token removed."""


class PushRejectedError(GitError):
    """The push was refused because the remote branch moved: fetch and redo the work."""


@dataclass(frozen=True)
class Changes:
    """What a commit changes, adds and removes, by path in the repo; the fields are the kinds, in report order.

    Attributes:
        changed: Files whose contents changed.
        added: New files.
        removed: Deleted files.
    """

    changed: tuple[PurePosixPath, ...] = ()
    added: tuple[PurePosixPath, ...] = ()
    removed: tuple[PurePosixPath, ...] = ()

    def by_kind(self) -> tuple[tuple[str, tuple[PurePosixPath, ...]], ...]:
        """Each kind of change, as its field name and its paths, in report order."""
        return tuple((field.name, getattr(self, field.name)) for field in dataclasses.fields(self))

    @property
    def written(self) -> tuple[PurePosixPath, ...]:
        """The files the commit leaves with new contents: the changed, then the added."""
        return (*self.changed, *self.added)

    def __bool__(self) -> bool:
        """True when the commit would change anything."""
        return any(paths for _, paths in self.by_kind())


def check_git_version() -> None:
    """Refuse a git too old to take the token from the environment.

    Raises:
        GitError: When git is missing or older than :data:`MIN_GIT`.
    """
    try:
        output = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout  # noqa: S607 - git from PATH, as the user runs it
    except OSError, subprocess.CalledProcessError:
        raise GitError(f"git isn't installed or doesn't run: install git {_MIN_TEXT} or newer") from None
    found = re.search(r"(\d+)\.(\d+)", output)
    if found is None:
        raise GitError(f"can't tell which git this is ({output.strip()!r}): lantern needs git {_MIN_TEXT} or newer")
    if (int(found.group(1)), int(found.group(2))) < MIN_GIT:
        raise GitError(f"{output.strip()} is too old: lantern needs git {_MIN_TEXT} or newer")


def _command(args: tuple[str, ...]) -> str:
    """The git command among its arguments, after any ``-c name=value`` settings."""
    index = 0
    while index < len(args) - 1 and args[index] == "-c":
        index += 2
    return args[index]


class Clone:
    """One clone of the notes repo: its folder, its remote URL and the token for it."""

    def __init__(self, path: Path, url: str, token: str | None, base_env: Mapping[str, str]) -> None:
        """Describe the clone; nothing runs yet.

        Args:
            path: The clone's folder, which may not exist yet; a relative one is taken from here.
            url: The notes repo's URL (or a local path, in tests).
            token: The token, or None.
            base_env: The environment git runs in, before the token is added.
        """
        self.path = path.absolute()  # git runs in other folders, where a relative path means something else
        self.url = url
        self._token = token
        self._env = auth.git_env(token, base_env)

    def git(
        self,
        *args: str,
        cwd: Path | None = None,
        input_text: str | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> str:
        """Run a git command in the clone.

        Args:
            *args: The command and its arguments, after ``git``.
            cwd: Where to run it; the clone by default.
            input_text: What to send on standard input.
            extra_env: Variables to add to the environment for this command.

        Returns:
            What git printed on standard output.

        Raises:
            AuthError: GitHub refused the token, or none was given.
            GitError: Any other failure, or the command ran over ``GIT_LIMIT_SECONDS``.
        """
        try:
            result = subprocess.run(  # noqa: S603 - fixed git commands; no shell
                ["git", *args],  # noqa: S607 - git from PATH, as the user runs it
                cwd=cwd or self.path,
                env={**self._env, **(extra_env or {})},
                input=input_text,
                capture_output=True,
                text=True,
                check=False,
                timeout=GIT_LIMIT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            raise GitError(f"git {_command(args)} took over {GIT_LIMIT_SECONDS:.0f} s and was stopped") from None
        if result.returncode == 0:
            return result.stdout
        said = auth.redact(f"{result.stderr}{result.stdout}".strip(), self._token)
        if _REFUSED.search(said):
            said += f"\n{REPO_ACCESS_FIX}" if _CANT_SEE_REPO in said else ""
            raise auth.AuthError(f"{auth.REFUSED}: run `lantern auth`\n{said}", said=said)
        raise GitError(f"git {_command(args)} failed: {said}")

    def clone(self) -> None:
        """Clone the repo's main branch into the folder, which must not exist."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.git("clone", "--quiet", "--branch", BRANCH, "--", self.url, str(self.path), cwd=self.path.parent)

    def remote_has_branch(self) -> bool:
        """Whether the remote has a main branch: a new, empty repo has none."""
        return bool(self.git("ls-remote", "--", self.url, f"refs/heads/{BRANCH}", cwd=self.path.parent).strip())

    def fetch(self) -> str:
        """Fetch the remote, from the clone's URL.

        Returns:
            The id of the remote's main branch.
        """
        self.git("remote", "set-url", REMOTE, self.url)
        self.git("fetch", "--quiet", "--prune", REMOTE)
        return self.remote_head()

    def remote_head(self) -> str:
        """The id of the remote's main branch as last fetched.

        Raises:
            GitError: When the clone has never fetched it.
        """
        return self.git("rev-parse", "--verify", "--quiet", f"refs/remotes/{REMOTE}/{BRANCH}^{{commit}}").strip()

    def reset_to_remote(self) -> None:
        """Fetch, then make the folder exactly the remote's main branch: no local commit or file left."""
        self.fetch()
        self.git("checkout", "--quiet", "--force", "-B", BRANCH, f"{REMOTE}/{BRANCH}")
        self.git("clean", "--quiet", "-ffdx")

    def stage_all(self) -> Changes:
        """Stage every change in the folder.

        Returns:
            What the next commit would add, change and remove.
        """
        self.git("add", "--all", "--force")  # the repo's .gitignore doesn't decide what is published
        output = self.git("diff", "--cached", "--name-status", "--no-renames", "-z")
        fields = output.split("\0")
        found: dict[str, list[PurePosixPath]] = {field.name: [] for field in dataclasses.fields(Changes)}
        for status, name in zip(fields[0::2], fields[1::2], strict=False):
            found[_KIND_OF_STATUS.get(status, "changed")].append(PurePosixPath(name))  # T, a type change, is a change
        return Changes(**{kind: tuple(paths) for kind, paths in found.items()})

    def commit(self, message: str) -> str:
        """Commit what is staged.

        Args:
            message: The whole commit message.

        Returns:
            The new commit's id.
        """
        self.git("commit", "--quiet", "--no-verify", "--file", "-", input_text=message)
        return self.git("rev-parse", "HEAD").strip()

    def push(self) -> None:
        """Push the main branch; never forced.

        Raises:
            PushRejectedError: The remote branch moved since the last fetch.
            AuthError: GitHub refused the token.
            GitError: Any other failure.
        """
        try:
            self.git("push", "--porcelain", REMOTE, f"HEAD:refs/heads/{BRANCH}")
        except GitError as problem:
            if "[rejected]" in str(problem):
                raise PushRejectedError(str(problem)) from None
            raise

    def export(self, commit: str, target: Path) -> None:
        """Write the files of a commit into a folder, exactly as committed (DESIGN.md §10.5).

        The commit's own ``.gitattributes`` is overridden, so no line ending, ``ident`` or filter
        changes a byte; a symbolic link or a submodule refuses the whole export before anything is
        written, and so does a path with ``..``, which ``git read-tree`` refuses itself.

        Args:
            commit: The commit's id.
            target: A missing or empty folder.

        Raises:
            GitError: When the commit holds an entry that can't be exported safely, or git fails.
        """
        with tempfile.TemporaryDirectory() as index_dir:
            index = {"GIT_INDEX_FILE": str(Path(index_dir) / "index")}
            self.git("read-tree", commit, extra_env=index)
            listed = self.git("ls-files", "--stage", "-z", extra_env=index)
            for entry in filter(None, listed.split("\0")):
                info, _, name = entry.partition("\t")
                mode = info.split(" ", 1)[0]
                if kind := _UNSAFE_MODES.get(mode):
                    raise GitError(f"{name} is {kind}, which the site doesn't publish: remove it from the notes repo")
            attributes = Path(self.git("rev-parse", "--absolute-git-dir").strip()) / "info" / "attributes"
            attributes.parent.mkdir(parents=True, exist_ok=True)
            attributes.write_text(_PLAIN_CHECKOUT, encoding="utf-8")
            target.mkdir(parents=True, exist_ok=True)
            self.git(
                "-c",
                "core.autocrlf=false",
                "checkout-index",
                "--all",
                "--force",
                f"--prefix={target.absolute()}/",
                extra_env=index,
            )

    def file_dates(self, commit: str) -> dict[PurePosixPath, datetime]:
        """When each file was last changed, as of a commit.

        Args:
            commit: The commit to look back from.

        Returns:
            Each file any commit touched, with its newest commit's time, in UTC. Files since
            removed are included.
        """
        output = self.git("log", "-z", f"--format={_COMMIT_MARK}%ct", "--name-only", "--no-renames", commit, "--")
        dates: dict[PurePosixPath, datetime] = {}
        when = None
        for token in output.split("\0"):
            if token.startswith(_COMMIT_MARK):
                when = datetime.fromtimestamp(int(token.removeprefix(_COMMIT_MARK)), UTC)
            elif token and when is not None:
                dates.setdefault(PurePosixPath(token.removeprefix("\n")), when)  # the first name follows a newline
        return dates

    def publishes(self, project: str) -> list[Publish]:
        """The project's publishes on the main branch as last fetched, newest first.

        Args:
            project: The project's name, as its commits' ``Lantern-Project`` trailer gives it.

        Returns:
            Each commit whose trailer names the project, with its time and its ``Lantern-Source``.

        Raises:
            GitError: When git can't read the log, e.g. before the first fetch.
        """
        trailer = "%(trailers:key={},valueonly,separator=%x20)"
        fields = ["%H", "%ct", trailer.format(space.PROJECT_TRAILER), trailer.format(space.SOURCE_TRAILER)]
        output = self.git("log", "-z", f"--format={'%x1f'.join(fields)}", f"{REMOTE}/{BRANCH}", "--")
        found = []
        for record in filter(None, output.split("\0")):
            commit, when, named, source = (part.strip() for part in record.split("\x1f"))
            if named == project:
                found.append(Publish(commit, datetime.fromtimestamp(int(when), UTC), source or None))
        return found


@dataclass(frozen=True)
class Publish:
    """A publish of a project: one commit in the notes repo.

    Attributes:
        commit: The commit's id.
        committed_at: When it was committed, in UTC.
        source: The project's commit it came from (its ``Lantern-Source``), or None when it names none.
    """

    commit: str
    committed_at: datetime
    source: str | None


def _local(folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, check=False)  # noqa: S603, S607 - fixed git commands, git from PATH


def listed_files(folder: Path) -> list[PurePosixPath] | None:
    """List the files git would commit under a folder: tracked ones, and untracked ones not ignored.

    Args:
        folder: A folder in a project.

    Returns:
        Paths relative to the folder, or None when it isn't in a git repo.
    """
    result = _local(folder, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    if result.returncode:
        return None
    return sorted({PurePosixPath(name) for name in result.stdout.split("\0") if name})


def uncommitted(folder: Path, paths: list[PurePosixPath]) -> list[PurePosixPath]:
    """Say which of some files have changes git hasn't committed.

    Args:
        folder: The folder the paths are relative to.
        paths: The files.

    Returns:
        Those with staged, unstaged or untracked changes; none when the folder isn't in a git repo.
    """
    if not paths:
        return []
    result = _local(
        folder, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", *map(str, paths)
    )
    if result.returncode:
        return []
    top = _local(folder, "rev-parse", "--show-prefix").stdout.strip()
    changed = {PurePosixPath(entry[3:]) for entry in result.stdout.split("\0") if len(entry) > 3}
    return [path for path in paths if PurePosixPath(top, path) in changed]


def source_commit(folder: Path) -> str | None:
    """Name the commit a project's published files come from.

    Args:
        folder: The published folder (the project's ``root``).

    Returns:
        The id of ``HEAD`` in the folder's git repo, or None when the folder isn't in one or has
        uncommitted or untracked files.
    """
    status = _local(folder, "status", "--porcelain", "--untracked-files=all", "--", ".")
    head = _local(folder, "rev-parse", "--verify", "--quiet", "HEAD")
    if status.returncode or status.stdout or head.returncode:
        return None
    return head.stdout.strip()
