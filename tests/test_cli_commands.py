"""The commands beyond ``check``, from setup to the threads ones, run as a person would."""

import io
import json
import stat
from collections.abc import Iterator
from importlib.metadata import version
from pathlib import Path

import pytest
from github_fake import REPO, TOKEN, FakeGitHub, Refusal, running
from helpers import NOTE_ID, PNG, PNG_NAME, git, note, write

from lantern import auth, cli, config, improve, settings
from lantern.cli import Exit, main
from lantern.forge import github
from lantern.forge.base import READER, Closure, ThreadMeta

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


# ── threads: feedback, reply, resolve ───────────────────────────────────────


@pytest.fixture
def threads_on(
    configured: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[FakeGitHub, github.GitHub]]:
    """The project published, with its threads on a fake GitHub."""
    run(["publish"], project)
    with running() as fake:
        forge = github.GitHub(REPO, TOKEN, api=fake.base)
        monkeypatch.setattr(cli, "_forge", lambda machine, env: forge)
        yield fake, forge


def asked(forge: github.GitHub, quote: str = "Some text.", page: str = "orbit/fetching/limits") -> int:
    meta = ThreadMeta(f"orbit/{NOTE_ID}", page, "c" * 40, "", quote, "", "")
    return forge.create(meta, "Why?").number


def test_feedback_lists_the_projects_open_threads_at_their_source_lines(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path
) -> None:
    _, forge = threads_on
    assert run(["feedback"], project) == (Exit.OK, "no open threads\n", "")
    number = asked(forge)
    code, out, err = run(["feedback"], project)
    assert (code, err) == (Exit.OK, "")
    assert out.startswith(f"#{number} · docs/fetching/limits.md:6 · your turn · opened ")
    assert "  │ you: Why?\n" in out
    code, out, _ = run(["feedback", "--json"], project)
    document = json.loads(out)
    assert (code, document["v"], document["threads"][0]["source"]) == (Exit.OK, 1, "docs/fetching/limits.md")


def test_feedback_downloads_the_files_a_thread_links_to_into_the_cache(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path
) -> None:
    _, forge = threads_on
    forge.add_file(PNG_NAME, PNG)
    number = asked(forge)
    forge.add_message(number, f"See ![shot](/api/files/{PNG_NAME})", READER)
    kept = settings.cache_dir() / improve.FILES_DIR / PNG_NAME
    code, out, _ = run(["feedback"], project)
    assert (code, kept.read_bytes()) == (Exit.OK, PNG)
    assert f"  file: {kept}\n" in out
    code, out, _ = run(["feedback", "--json"], project)
    [message] = [message for message in json.loads(out)["threads"][0]["messages"] if message["files"]]
    assert message["files"] == [{"name": PNG_NAME, "path": str(kept)}]


def test_feedback_for_every_project_runs_outside_one(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path, tmp_path: Path
) -> None:
    _, forge = threads_on
    number = asked(forge)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    code, out, _ = run(["feedback", "--all"], elsewhere)
    assert code == Exit.OK
    assert out.startswith(f"#{number} · orbit/fetching/limits.md:6 · ")
    code, _, err = run(["feedback"], elsewhere)
    assert code == Exit.ERROR
    assert "lantern.yaml" in err


def test_reply_answers_as_the_speaker(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, forge = threads_on
    number = asked(forge)
    assert run(["reply", f"#{number}", "Because.", "--as", "me"], project) == (
        Exit.OK,
        f"answered #{number} as me\n",
        "",
    )
    monkeypatch.setenv(improve.AGENT_ENV, "claude")
    run(["reply", str(number), "As the agent."], project)
    write(project, {"answer.md": "From a file.\n"})
    run(["reply", str(number), "--file", "answer.md", "--as", "gemini"], project)
    bodies = [comment["body"] for comment in fake.comments[number]]
    assert bodies == [
        "<!-- lantern author=me -->\nBecause.",
        "<!-- lantern author=claude -->\nAs the agent.",
        "<!-- lantern author=gemini -->\nFrom a file.\n",
    ]


def test_reply_to_a_closed_thread_opens_it_again(threads_on: tuple[FakeGitHub, github.GitHub], project: Path) -> None:
    fake, forge = threads_on
    number = asked(forge)
    forge.close(number, Closure(how="done"))
    said = run(["reply", str(number), "More.", "--as", "me"], project)[1]
    assert said == f"answered #{number} as me, and opened it again\n"
    assert fake.issues[number]["state"] == "open"


@pytest.mark.parametrize(
    ("args", "said"),
    [
        (["reply", "1"], 'give the answer as text or with --file: lantern reply 42 "…" --as <name>'),
        (["reply", "1", "text", "--file", "a.md"], "give the answer as text or with --file, not both"),
        (["reply", "1", "text", "--as", "two words"], "'two words' can't name who is answering"),
        (["reply", "1", "text"], "say who is answering: --as <name>, or set $LANTERN_AGENT"),
        (["reply", "1", "text", "--as", "you"], "'you' is the reader's name"),
        (["reply", "1", "--file", "missing.md", "--as", "me"], "missing.md: No such file or directory"),
        (
            ["reply", "1", "--file", "binary.md", "--as", "me"],
            "binary.md isn't UTF-8 text: give the answer as a Markdown file",
        ),
        (["reply", "9", "text", "--as", "me"], "there is no thread #9: `lantern feedback` lists them"),
        (["reply", "x", "text"], "'x' isn't a thread's number: give it as 42 or #42"),
        (["reply", "0", "text"], "'0' isn't a thread's number"),
        (["resolve", "9", "--note", "why"], "there is no thread #9"),
    ],
)
def test_threads_commands_say_what_is_wrong(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path, args: list[str], said: str
) -> None:
    asked(threads_on[1])
    (project / "binary.md").write_bytes(b"\xff\xfe\x00")
    code, _, err = run(args, project)
    assert code == Exit.ERROR
    assert said in err


def test_resolve_closes_with_the_newest_publish_or_a_note(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path, configured: Path
) -> None:
    fake, forge = threads_on
    number = asked(forge)
    fake.issues[number]["created_at"] = "2099-01-01T00:00:00Z"  # asked after every publish
    code, _, err = run(["resolve", str(number)], project)
    assert code == Exit.ERROR
    assert "orbit hasn't been published since" in err
    fake.issues[number]["created_at"] = "2026-01-01T00:00:00Z"  # asked before the publish
    code, out, _ = run(["resolve", str(number)], project)
    head = git(configured, "rev-parse", "main").strip()
    assert (code, out) == (Exit.OK, f"closed #{number}: updated in {head[:7]}, from uncommitted\n")
    assert run(["resolve", str(number), "--note", "x"], project)[1] == (
        f"#{number} is already closed (updated in {head[:7]}): nothing changed\n"
    )
    other = asked(forge)
    assert run(["resolve", str(other), "--note", "answered"], project)[1] == f"closed #{other}: resolved: answered\n"


def test_a_token_github_refuses_for_threads_exits_3(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path
) -> None:
    fake, _ = threads_on
    fake.refuse(r"GET .*", Refusal(401, message="Bad credentials"))
    code, _, err = run(["feedback"], project)
    assert code == Exit.AUTH
    assert "Bad credentials: run `lantern auth`" in err


def test_threads_need_a_github_repo_and_a_token(configured: Path, project: Path) -> None:
    code, _, err = run(["feedback"], project)
    assert code == Exit.ERROR
    assert "threads are kept on GitHub, and the notes repo" in err
    run(["setup", "--repo", "https://github.com/owner/lantern-notes.git"], project)
    code, _, err = run(["reply", "1", "hi", "--as", "me"], project)
    assert (code, err) == (Exit.AUTH, "lantern: there is no token: run `lantern auth`\n")


def test_publish_names_open_threads_on_the_notes_it_removes(
    threads_on: tuple[FakeGitHub, github.GitHub], project: Path
) -> None:
    fake, forge = threads_on
    number = asked(forge)
    (project / "docs/fetching/limits.md").unlink()
    code, out, _ = run(["publish", "--dry-run"], project)
    assert code == Exit.OK
    assert f"1 open thread on removed notes: #{number}; they stay open" in out
    fake.refuse(r"GET .*", Refusal(500, times=5))
    code, out, _ = run(["publish"], project)
    assert code == Exit.OK
    assert "couldn't check threads on the removed notes (GitHub answered 500" in out
    assert "pushed " in out
