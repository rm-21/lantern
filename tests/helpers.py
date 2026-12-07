import hashlib
import json
import os
import socket
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

from lantern import attachments, auth, git_repo, improve, space
from lantern.check import Finding, check, folder_tree, load_manifest
from lantern.forge.base import READER, Closure, Health, Message, NotFoundError, Thread, ThreadMeta
from lantern.git_repo import Clone
from lantern.service import app, build_loop, threads

NOTE_ID = "01JF3K8V2M"
GALLERY = (Path(__file__).parent / "gallery.md").read_text(encoding="utf-8")
"""The kit's gallery: one example of everything a note can hold (DESIGN.md §7.1)."""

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


def git(cwd: Path, *args: str) -> str:
    """Run git in a folder and return its output."""
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout  # noqa: S603, S607 - test git calls


@pytest.fixture
def git_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home folder and git config of the test's own, with no token or agent name in the environment."""
    home = tmp_path / "home"
    home.mkdir()
    config = home / ".gitconfig"
    config.write_text("[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in (auth.TOKEN_ENV, improve.AGENT_ENV, "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def remote(tmp_path: Path, git_home: Path) -> Path:
    """A bare notes repo whose main branch holds one commit with ``.lantern/meta.yaml``."""
    work = write(tmp_path / "seed", {str(space.META_FILE): f"format: {space.SPACE_FORMAT}\n"})
    git(work, "init", "--quiet", "--initial-branch", "main")
    git(work, "add", "--all")
    git(work, "commit", "--quiet", "-m", "Start the space")
    bare = tmp_path / "remote.git"
    git(tmp_path, "clone", "--quiet", "--bare", str(work), str(bare))
    return bare


def folder_tree_check(files: Files) -> list[Finding]:
    """Check files laid out as a space, with a ``.lantern.json`` for each project."""
    with tempfile.TemporaryDirectory() as folder:
        top = write(Path(folder), files)
        for project in {PurePosixPath(name).parts[0] for name in files}:
            write(top, {f"{project}/.lantern.json": project_file(project)})
        tree = folder_tree(top)
        return check(tree, tree.paths(), load_manifest())


def head_of(remote: Path) -> str:
    """The commit the remote's main branch points at."""
    return git(remote, "rev-parse", git_repo.BRANCH).strip()


def commit_publish(work: Path, project: str, when: datetime | None = None) -> str:
    """Commit and push everything in ``work`` as a publish of ``project`` would, at ``when``; returns the commit."""
    git(work, "add", "--all")
    message = space.commit_message(f"{project}: changes", project, "f" * 40)
    stamp = (when or datetime.now(UTC)).isoformat()
    env = {**os.environ, "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
    subprocess.run(["git", "commit", "--quiet", "-m", message], cwd=work, env=env, check=True)  # noqa: S603, S607 - a test's git
    git(work, "push", "--quiet")
    return git(work, "rev-parse", "HEAD").strip()


def clone_at(path: Path, url: str) -> Clone:
    """A clone with no token, in this process's environment."""
    return Clone(path, url, None, os.environ)


def push_from_elsewhere(remote: Path, tmp_path: Path, files: Mapping[str, str | bytes | None]) -> None:
    """Push a commit from another clone, as the other machine would; a None content deletes the file."""
    other = tmp_path / "other-machine"
    if other.exists():
        git(other, "pull", "--quiet")
    else:
        git(tmp_path, "clone", "--quiet", str(remote), str(other))
    for name, content in files.items():
        if content is None:
            (other / name).unlink()
        else:
            write(other, {name: content})
    git(other, "add", "--all")
    git(other, "commit", "--quiet", "-m", "from the other machine")
    git(other, "push", "--quiet")


SERVICE_START = datetime(2026, 12, 5, 9, tzinfo=UTC)
"""When the service tests' clock starts."""


def good_space() -> dict[str, str]:
    """A space with one project and one note that builds."""
    return {"orbit/.lantern.json": project_file("Orbit"), "orbit/a.md": note()}


class Clock:
    """A clock the test moves by hand, starting at ``SERVICE_START``."""

    def __init__(self) -> None:
        self.now = SERVICE_START

    def __call__(self) -> datetime:
        return self.now


def service_builder(tmp_path: Path, url: str, render: build_loop.Renderer, clock: Clock) -> build_loop.Builder:
    """A build loop with its data folder in ``tmp_path/data``, fetching ``url``."""
    data = tmp_path / "data"
    clone = clone_at(data / build_loop.REPO_DIR, url)
    return build_loop.Builder(data, clone, load_manifest(), render=render, clock=clock)


class FakeForge:
    """A forge in memory (DESIGN.md §13): records each call, and raises ``fail`` while it is set.

    ``fail`` is raised from every call, or only from the one ``failing`` names.
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.stored: dict[int, Thread] = {}
        self.files: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.fail: Exception | None = None
        self.failing: str | None = None
        self.token_expires_at: datetime | None = None
        self.while_listing: Callable[[], object] | None = None
        """Run in the middle of listing threads, as another request would."""

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if self.fail is not None and self.failing in (None, name):
            raise self.fail

    def _get(self, number: int) -> Thread:
        if number not in self.stored:
            raise NotFoundError(f"no Lantern thread #{number}")
        return self.stored[number]

    def setup(self) -> None:
        self._call("setup")

    def threads(self, project: str | None) -> list[Thread]:
        self._call("threads")
        found = [thread for thread in self.stored.values() if project in (None, thread.meta.project)]
        if self.while_listing is not None:
            self.while_listing()
        return found

    def thread(self, number: int) -> Thread:
        self._call("thread")
        return self._get(number)

    def create(self, meta: ThreadMeta, body: str) -> Thread:
        self._call("create")
        number = len(self.stored) + 1
        self.stored[number] = Thread(number, meta, (Message(READER, body, self.clock()),))
        return self.stored[number]

    def add_message(self, number: int, body: str, author: str) -> Message:
        self._call("add_message")
        thread = self._get(number)
        message = Message(author, body, self.clock())
        self.stored[number] = replace(thread, messages=(*thread.messages, message))
        return message

    def close(self, number: int, closure: Closure) -> Thread:
        self._call("close")
        self.stored[number] = replace(self._get(number), closure=closure)
        return self.stored[number]

    def reopen(self, number: int) -> None:
        self._call("reopen")
        self.stored[number] = replace(self._get(number), closure=None)

    def add_file(self, name: str, data: bytes) -> None:
        self._call("add_file")
        self.files[name] = data

    def file(self, name: str) -> bytes:
        self._call("file")
        if name not in self.files:
            raise NotFoundError(f"no file {name}")
        return self.files[name]

    def health(self) -> Health:
        self._call("health")
        return Health(self.token_expires_at)


def free_port() -> int:
    """A port on 127.0.0.1 that nothing listens on now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def serve_app(
    builder: build_loop.Builder,
    clock: Clock,
    *,
    with_threads: bool,
    origin: str | None,
    port: int = 0,
    threads_off: str = app.NO_FORGE,
) -> Iterator[tuple[int, FakeForge]]:
    """Run the web server on 127.0.0.1 in a thread over a fake forge; yields its port and the forge, then stops it."""
    forge = FakeForge(clock)
    api = threads.Threads(forge, builder.served, clock, builder.data / app.FILES_DIR) if with_threads else None
    server = app.make_server(builder, "127.0.0.1", port, api=api, origin=origin, threads_off=threads_off)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield server.server_address[1], forge
    server.shutdown()
    server.server_close()


# ── files attached to threads ────────────────────────────────────────────────

KIND = {kind.extension: kind for kind in attachments.KINDS}
"""Each kind of file taken, by its extension."""
PNG = b"\x89PNG\r\n\x1a\nscreenshot"
PNG_NAME = f"{hashlib.sha256(PNG).hexdigest()}.png"
PDF = b"%PDF-1.7\nreport"
PDF_NAME = f"{hashlib.sha256(PDF).hexdigest()}.pdf"
