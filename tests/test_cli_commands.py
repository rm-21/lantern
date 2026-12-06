"""The commands beyond ``check``: setup, auth, init, new, publish, unpublish and serve, run as a person would."""

import io
import stat
from importlib.metadata import version
from pathlib import Path

import pytest
from helpers import git, note, write

from lantern import auth, config, settings
from lantern.cli import Exit, main

CONFIG = "version: 1\nproject_id: 7Q2MX9KD4T\nname: orbit\ntitle: Orbit\nsummary: Trading research.\nroot: docs\n"


BLANK = "  "
TYPED = "github_pat_TESTONLY\n"


class FakeTerminal:
    def __init__(self, *, answer: bool = True, secret: str = "") -> None:
        self.answer = answer
        self.typed = secret
        self.asked: list[str] = []

    def confirm(self, question: str) -> bool:
        self.asked.append(question)
        return self.answer

    def secret(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.typed


def run(args: list[str], cwd: Path, terminal: FakeTerminal | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(args, cwd=cwd, out=out, err=err, terminal=terminal)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def project(tmp_path: Path, git_home: Path) -> Path:
    return write(
        tmp_path / "project",
        {"lantern.yaml": CONFIG, "docs/index.md": note(note_id="A000000001"), "docs/fetching/limits.md": note()},
    )


@pytest.fixture
def configured(remote: Path, project: Path) -> Path:
    run(["setup", "--repo", str(remote), "--site", "https://lantern.example.com/"], project)
    return remote


def test_setup_shows_and_stores_the_settings(project: Path, git_home: Path) -> None:
    assert run(["setup"], project) == (Exit.OK, "repo: (not set)\nsite: (not set)\n", "")
    code, out, _ = run(["setup", "--repo", "https://github.com/example/lantern-notes.git"], project)
    assert code == Exit.OK
    assert "repo: https://github.com/example/lantern-notes.git\nsite: (not set)\n" in out
    run(["setup", "--site", "https://lantern.example.com"], project)
    run(["setup", "--repo", " https://github.com/example/lantern-notes.git "], project)
    assert settings.load(settings.settings_file()) == settings.Settings(
        "https://github.com/example/lantern-notes.git", "https://lantern.example.com"
    )
    run(["setup", "--site", ""], project)
    assert settings.load(settings.settings_file()).site is None


def test_publish_without_a_repo_says_to_run_setup(project: Path) -> None:
    code, _, err = run(["publish"], project)
    assert code == Exit.ERROR
    assert "run `lantern setup --repo" in err


def test_publish_prints_the_changes_and_the_page_links(configured: Path, project: Path) -> None:
    code, out, err = run(["publish", "--dry-run"], project)
    assert (code, err) == (Exit.OK, "")
    assert out.endswith("dry run: nothing pushed\n")
    code, out, _ = run(["publish"], project)
    assert code == Exit.OK
    assert "added: orbit/fetching/limits.md\n" in out
    assert "  https://lantern.example.com/orbit/\n" in out
    assert "  https://lantern.example.com/orbit/fetching/limits/\n" in out
    assert (
        git(configured, "log", "-1", "--format=%(trailers:key=Lantern-Source,valueonly)", "main") == "uncommitted\n\n"
    )
    assert run(["publish"], project)[1] == "nothing to publish\n"


def test_publish_records_the_project_commit(configured: Path, project: Path) -> None:
    git(project, "init", "--quiet")
    git(project, "add", "--all")
    git(project, "commit", "--quiet", "-m", "notes")
    head = git(project, "rev-parse", "HEAD").strip()
    run(["publish", "-m", "First notes"], project)
    message = git(configured, "log", "-1", "--format=%B", "main")
    assert message.startswith("First notes\n\n")
    assert f"Lantern-Source: {head}\n" in message


def test_publish_with_errors_exits_2_and_pushes_nothing(configured: Path, project: Path) -> None:
    write(project, {"docs/bad.md": "no front matter\n"})
    code, out, _ = run(["publish"], project)
    assert code == Exit.CHECK_FAILED
    assert out.startswith("docs/bad.md:1: error [front-matter]")
    assert out.endswith("nothing pushed: fix the errors, then publish again\n")


def test_takeover_and_unpublish_need_a_terminal_and_a_yes(configured: Path, project: Path) -> None:
    run(["publish"], project)
    for args in (["publish", "--takeover"], ["unpublish", "--name", "orbit"]):
        code, _, err = run(args, project)
        assert (code, err) == (Exit.ERROR, f"lantern: `lantern {' '.join(args)}` needs a terminal: run it yourself\n")
        no = FakeTerminal(answer=False)
        assert run(args, project, no)[:2] == (Exit.OK, "nothing done\n")
        assert no.asked
    code, out, _ = run(["unpublish", "--name", "orbit"], project, FakeTerminal())
    assert code == Exit.OK
    assert "removed: orbit/index.md\n" in out
    assert out.endswith("'orbit' leaves the site within about 2 minutes\n")
    assert "pages are live" not in out


def test_a_file_lantern_cant_read_or_write_is_named_not_a_traceback(project: Path) -> None:
    auth.token_file().mkdir(parents=True)  # a folder where the token goes
    code, _, err = run(["auth"], project, FakeTerminal(secret=TYPED))
    assert (code, "Traceback" in err) == (Exit.ERROR, False)
    assert f"{auth.token_file()}: Is a directory" in err
    (project / "docs/index.md").chmod(0)
    try:
        code, _, err = run(["check"], project)
    finally:
        (project / "docs/index.md").chmod(0o600)
    assert (code, "docs/index.md: Permission denied" in err) == (Exit.ERROR, True)


def test_an_os_error_without_a_file_or_reason_still_says_something(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise OSError("disk trouble")

    monkeypatch.setattr(config, "load", fail)
    assert run(["check"], project)[::2] == (Exit.ERROR, "lantern: disk trouble: fix it, then run the command again\n")


def test_a_terminal_is_asked_for_before_the_settings(project: Path) -> None:
    for args in (["publish", "--takeover"], ["unpublish", "--name", "orbit"]):
        assert "needs a terminal" in run(args, project)[2]


def test_publish_without_a_site_prints_paths_and_says_how_to_set_it(remote: Path, project: Path) -> None:
    run(["setup", "--repo", str(remote)], project)
    code, out, _ = run(["publish"], project)
    assert code == Exit.OK
    assert "  /orbit/fetching/limits/\n" in out
    assert out.endswith("(run `lantern setup --site <address>` to see these as full links)\n")


def test_auth_stores_the_token_from_a_hidden_prompt(project: Path) -> None:
    assert run(["auth"], project)[0] == Exit.ERROR
    assert run(["auth"], project, FakeTerminal(secret=BLANK))[0] == Exit.ERROR
    code, out, _ = run(["auth"], project, FakeTerminal(secret=TYPED))
    assert code == Exit.OK
    assert str(auth.token_file()) in out
    assert auth.token_file().read_text() == TYPED
    assert stat.S_IMODE(auth.token_file().stat().st_mode) == 0o600


def test_a_refused_token_exits_3(project: Path, tmp_path: Path) -> None:
    # git repeats the missing repo's path in its error, so it reads as GitHub's refusal would
    run(["setup", "--repo", str(tmp_path / "Authentication failed")], project)
    code, _, err = run(["publish"], project)
    assert code == Exit.AUTH
    assert "run `lantern auth`" in err


def test_init_shows_then_writes(tmp_path: Path, git_home: Path) -> None:
    root = write(tmp_path / "p", {"notes/a.md": "# A\n\nText.\n"})
    code, out, _ = run(["init"], root)
    assert code == Exit.OK
    assert "notes/a.md: add front matter; add id " in out
    assert out.endswith("or name the files and folders to keep: `lantern init <paths…> --write`\n")
    assert not (root / "lantern.yaml").exists()
    code, out, _ = run(["init", "--write"], root)
    assert code == Exit.OK
    assert "wrote lantern.yaml and changed 1 note" in out
    assert run(["init"], root)[0] == Exit.ERROR


def test_init_takes_paths_from_where_it_runs(tmp_path: Path, git_home: Path) -> None:
    root = write(tmp_path / "p", {"notes/a.md": "# A\n", "notes/b.md": "# B\n"})
    code, out, _ = run(["init", "notes/b.md", "--write"], root)
    assert code == Exit.OK
    assert "notes/a.md" not in out
    assert (root / "notes/a.md").read_text() == "# A\n"
    assert (root / "notes/b.md").read_text().startswith("---\nid: ")
    code, _, err = run(["init", "../elsewhere"], write(tmp_path / "q", {"a.md": "x\n"}))
    assert code == Exit.ERROR
    assert "../elsewhere is outside" in err


def test_version_says_which_lantern_this_is(tmp_path: Path) -> None:
    code, out, _ = run(["--version"], tmp_path)
    assert (code, out) == (Exit.OK, f"lantern {version('lantern')}\n")


def test_new_creates_a_note_and_warns_when_it_wont_be_published(project: Path) -> None:
    code, out, _ = run(["new", "Rate limits", "--dir", "fetching"], project / "docs")
    assert (code, out) == (Exit.OK, "created fetching/rate-limits.md: write its summary and text\n")
    write(project, {"lantern.yaml": CONFIG + "exclude: ['drafts/**']\n"})
    _, out, _ = run(["new", "Later", "--dir", "drafts"], project)
    assert "won't be published" in out
    assert run(["new", "Rate limits", "--dir", "fetching"], project)[0] == Exit.ERROR


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("repo: [1]\n", "must hold only repo and site, as text"),
        ("url: https://example.com\n", "must hold only repo and site, as text"),
        ("repo: [\n", "can't be read (expected"),
        (b"\xff\xfe", "can't be read (isn't UTF-8)"),
    ],
)
def test_a_bad_settings_file_is_an_error(project: Path, content: str | bytes, message: str) -> None:
    write(settings.settings_file().parent, {"settings.yaml": content})
    code, _, err = run(["publish"], project)
    assert code == Exit.ERROR
    assert message in err
    assert "Traceback" not in err


def test_a_settings_file_that_cant_be_read_or_written_is_an_error(project: Path) -> None:
    settings.settings_file().mkdir(parents=True)  # a folder where the file goes
    for args in (["setup"], ["setup", "--repo", "https://github.com/example/lantern-notes.git"], ["publish"]):
        code, _, err = run(args, project)
        assert code == Exit.ERROR
        assert "can't be read" in err
        assert "Traceback" not in err
    settings.settings_file().rmdir()
    settings.settings_file().parent.chmod(0o500)
    try:
        code, _, err = run(["setup", "--repo", "https://github.com/example/lantern-notes.git"], project)
    finally:
        settings.settings_file().parent.chmod(0o700)
    assert (code, "can't be written" in err) == (Exit.ERROR, True)


def test_serve_without_the_repo_url_says_to_set_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANTERN_REPO_URL", raising=False)
    code, _, err = run(["serve", "--data", str(tmp_path)], tmp_path)
    assert code == Exit.ERROR
    assert err == "lantern: LANTERN_REPO_URL isn't set: set it to the notes repo's URL\n"


@pytest.mark.parametrize("port", ["99999", "-1", "http"])
def test_serve_refuses_a_port_that_isnt_one(tmp_path: Path, port: str) -> None:
    code, _, err = run(["serve", "--port", port], tmp_path)
    assert code == Exit.ERROR
    assert "isn't a port: give a number from 0 to 65535" in err
