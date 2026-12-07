"""The token: where it comes from, how git gets it, and keeping it out of messages (DESIGN.md §10.1)."""

import base64
import io
import logging
import os
import stat
from pathlib import Path

import pytest
from helpers import clone_at, git

from lantern import auth
from lantern.git_repo import Clone, GitError

TOKEN = "github_pat_TESTONLY0123456789"  # noqa: S105 - a fake token for the tests
BASIC = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()


def test_the_environment_wins_over_the_file_unless_empty(tmp_path: Path) -> None:
    file = tmp_path / "token"
    assert auth.read_token({}, file) is None
    auth.store_token(TOKEN, file)
    assert stat.S_IMODE(file.stat().st_mode) == 0o600  # a new file, as on the first run
    assert auth.read_token({}, file) == TOKEN
    assert auth.read_token({auth.TOKEN_ENV: " other \n"}, file) == "other"
    assert auth.read_token({auth.TOKEN_ENV: ""}, file) == TOKEN


def test_an_unreadable_token_file_says_to_run_auth(tmp_path: Path) -> None:
    file = tmp_path / "token"
    file.write_bytes(b"\xff\xfe")
    with pytest.raises(auth.AuthError, match="run `lantern auth`"):
        auth.read_token({}, file)


def test_the_token_file_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    file = tmp_path / "config/lantern/token"
    file.parent.mkdir(parents=True)
    file.write_text("old\n")
    file.chmod(0o644)
    auth.store_token(TOKEN, file)
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert file.read_text() == f"{TOKEN}\n"


def test_git_gets_the_token_for_github_only_and_never_prompts() -> None:
    base = {"PATH": "/bin", "GIT_TRACE": "1", "GIT_TRACE_CURL": "1", "GIT_CURL_VERBOSE": "1", "GIT_CONFIG_COUNT": "1"}
    env = auth.git_env(TOKEN, base)
    assert not {"GIT_TRACE", "GIT_TRACE_CURL", "GIT_CURL_VERBOSE"} & set(env)
    assert env["GIT_CONFIG_COUNT"] == "3"  # after the one already set
    assert (env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]) == ("credential.helper", "")
    assert env["GIT_CONFIG_KEY_2"] == "http.https://github.com/.extraHeader"
    assert env["GIT_CONFIG_VALUE_2"] == f"Authorization: Basic {BASIC}"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_CONFIG_KEY_2" not in auth.git_env(None, {})


def test_git_gets_the_settings_asked_for_after_the_token() -> None:
    env = auth.git_env(TOKEN, {"GIT_CONFIG_COUNT": "1"}, [("core.hooksPath", "/dev/null")])
    assert env["GIT_CONFIG_COUNT"] == "4"
    assert (env["GIT_CONFIG_KEY_3"], env["GIT_CONFIG_VALUE_3"]) == ("core.hooksPath", "/dev/null")


def test_redact_removes_both_forms() -> None:
    assert auth.redact(f"a {TOKEN} b {BASIC}", TOKEN) == "a <token> b <token>"
    assert auth.redact("nothing", None) == "nothing"


def test_the_token_stays_out_of_the_clone_and_its_errors(tmp_path: Path, remote: Path) -> None:
    clone = Clone(tmp_path / "scratch", str(remote), TOKEN, os.environ)
    clone.clone()
    assert TOKEN not in (clone.path / ".git/config").read_text()
    assert TOKEN not in git(clone.path, "config", "--list")
    with pytest.raises(GitError, match="<token>") as raised:
        clone.git("checkout", TOKEN)
    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize(
    "said",
    [
        "Authentication failed",
        "could not read Username",
        "terminal prompts disabled",
        "returned error: 403",
        "returned error: 401",
        "Permission to example/lantern-notes.git denied",
        "Write access to repository not granted",
        "Invalid username or token",
    ],
)
def test_a_refused_token_is_an_auth_error(tmp_path: Path, remote: Path, said: str) -> None:
    clone = clone_at(tmp_path / "scratch", str(remote))
    clone.clone()
    with pytest.raises(auth.AuthError, match="run `lantern auth`"):
        clone.git("checkout", said)  # git repeats the name in its error, as a refusal reads


def test_the_log_filter_removes_the_token_from_messages_and_tracebacks() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(auth.RedactingFilter(TOKEN))
    logger = logging.getLogger("test-redaction")
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logger.warning("git said %s", TOKEN)
        try:
            raise ValueError(f"header {BASIC}")
        except ValueError:
            logger.exception("failed")
    finally:
        logger.removeHandler(handler)
    written = stream.getvalue()
    assert TOKEN not in written
    assert BASIC not in written
    assert written.count("<token>") == 2
    assert "ValueError: header <token>" in written
