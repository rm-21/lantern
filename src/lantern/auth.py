"""The token: where it comes from, how git gets it, and keeping it out of messages (DESIGN.md §10.1).

The token reaches git only through environment variables, as an ``extraHeader`` scoped to
``https://github.com/``, so it is never in a command line, a URL, ``.git/config`` or a log. Other settings a
caller gives git travel the same way.
"""

import base64
import logging
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from lantern import settings

TOKEN_ENV = "LANTERN_TOKEN"  # noqa: S105 - the variable's name, not a token
"""Holds the token instead of the machine's token file, when set."""
SERVICE_TOKEN_FILE = Path("/run/lantern/token")
"""The service's token, mounted read-only into its container (DESIGN.md §15.1)."""
GITHUB = "https://github.com/"
"""The only place git sends the token."""
_TRACING = ("GIT_TRACE", "GIT_CURL_VERBOSE")
"""Prefixes of git's tracing variables, which would write headers to a log."""


REFUSED = "GitHub refused the token, or there is none"
"""How a refused token is reported, by the CLI and by the service alike."""


class AuthError(Exception):
    """The token is missing, expired or refused; the message says to run ``lantern auth`` (the service words its own).

    Attributes:
        said: What git said when GitHub refused the token, with any hint; empty for other problems.
    """

    def __init__(self, message: str, said: str = "") -> None:
        """Make the error.

        Args:
            message: What is wrong and what to do.
            said: What git said, when GitHub refused the token.
        """
        super().__init__(message)
        self.said = said


def service_token_fix() -> str:
    """What fixes the service's token when GitHub refuses it: said the same wherever it is refused."""
    return f"put a valid token in {SERVICE_TOKEN_FILE} or set {TOKEN_ENV}"


def token_file() -> Path:
    """This machine's token file: ``~/.config/lantern/token``."""
    return settings.config_dir() / "token"


def read_token(env: Mapping[str, str], file: Path) -> str | None:
    """Find the token: ``LANTERN_TOKEN``, else the token file.

    Args:
        env: The environment.
        file: The token file to fall back on.

    Returns:
        The token with surrounding space removed, or None when neither holds one.

    Raises:
        AuthError: The token file exists but can't be read.
    """
    if token := env.get(TOKEN_ENV, "").strip():
        return token
    try:
        return file.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None
    except OSError, UnicodeDecodeError:
        raise AuthError(f"{file} can't be read: run `lantern auth` to write it again") from None


def store_token(token: str, file: Path) -> None:
    """Write the token file, readable by its owner only (mode 600).

    Args:
        token: The token.
        file: Where it goes; its folder is created if missing.
    """
    file.parent.mkdir(parents=True, exist_ok=True)
    file.unlink(missing_ok=True)  # a new file gets mode 600 before any byte is written
    descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(f"{token}\n")


def git_env(token: str | None, base: Mapping[str, str], config: Sequence[tuple[str, str]] = ()) -> dict[str, str]:
    """The environment to run git in.

    Git never prompts and uses no stored credentials; with a token, it sends it to GitHub only. Git's
    tracing variables are removed.

    Args:
        token: The token, or None to send none (a local repo, or a missing token).
        base: The environment to start from.
        config: More git settings, as ``(key, value)``, given the same way: above every config file.

    Returns:
        A new environment.
    """
    env = {key: value for key, value in base.items() if not key.startswith(_TRACING)}
    entries = [("credential.helper", "")]  # an empty value drops every configured helper
    if token is not None:
        entries.append((f"http.{GITHUB}.extraHeader", f"Authorization: Basic {_basic(token)}"))
    entries.extend(config)
    first = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    for index, (key, value) in enumerate(entries, start=first):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    env["GIT_CONFIG_COUNT"] = str(first + len(entries))
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["LC_ALL"] = "C"  # git's messages in English, so refusals can be recognised
    return env


def redact(text: str, token: str | None) -> str:
    """Remove the token, plain or in its header form, from text about to be shown.

    Args:
        text: An error message or git's output.
        token: The token, or None.

    Returns:
        The text with each copy replaced by ``<token>``.
    """
    if not token:
        return text
    return text.replace(_basic(token), "<token>").replace(token, "<token>")


def _basic(token: str) -> str:
    """The token as HTTP Basic credentials, the form git sends."""
    return base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")


class RedactingFilter(logging.Filter):
    """A log filter that removes the token from every record before it is written."""

    def __init__(self, token: str | None) -> None:
        """Make the filter.

        Args:
            token: The token, or None.
        """
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        """Replace the record's message with its redacted text; never drops a record.

        Args:
            record: The record about to be written.

        Returns:
            True.
        """
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
            record.exc_text = None
        record.msg = redact(text, self._token)
        record.args = None
        return True
