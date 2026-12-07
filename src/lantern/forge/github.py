"""Threads stored as GitHub Issues in the notes repo: the only code that knows GitHub (DESIGN.md §8.3).

A thread is an issue labelled ``lantern`` and ``project:<name>``: its body is the question, then a
hidden block holding the :class:`~lantern.forge.base.ThreadMeta`; an issue without a valid block
isn't a Lantern thread. Each message is a comment starting with a hidden ``author=`` mark (a comment
without one was written on GitHub, by the reader). Closing adds a comment marked with how it was
closed; a thread closed on GitHub without one is done. Files attached to threads are kept on their
own branch, ``attachments``, one commit each, so the notes' branch never carries them. It speaks to
the REST API with the standard library only, so the CLI needs nothing more.
"""

import base64
import http.client
import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from email.message import Message as Headers
from typing import cast

from lantern import VERSION, attachments
from lantern.forge.base import (
    READER,
    AuthFailedError,
    Closure,
    ForgeError,
    Health,
    Message,
    NotFoundError,
    RateLimitedError,
    Thread,
    ThreadMeta,
    author_problem,
)

API = "https://api.github.com"
LABEL = "lantern"
"""Every thread's label; ``feedback --all`` and the backup list by it."""
PROJECT_LABEL = "project:"
"""The prefix of the label naming a thread's project."""
LABEL_MAX = 50
"""The longest label GitHub keeps; ``project:<name>`` has to fit."""
_GONE = frozenset({404, 410})
"""What GitHub answers for an issue that isn't there, or was deleted or moved."""
TITLE_QUOTE_CHARS = 60
"""How much of the passage an issue's title shows."""
TIMEOUT_SECONDS = 20.0
PAGE_SIZE = 100
EXPIRY_HEADER = "github-authentication-token-expiration"
"""The header saying when the token stops working; without it, it doesn't expire."""
COMMIT = re.compile(r"[0-9a-f]{7,40}")
"""A commit id, as a closure names it."""
FILES_BRANCH = "attachments"
"""The branch files attached to threads are kept on; it shares no history with the notes."""
FILES_README = (
    "# Files attached to Lantern threads\n\n"
    "Each file is named by the SHA-256 of its contents. Messages in the threads link to them; Lantern adds them.\n"
)
"""The first commit's one file, which explains the branch."""
JSON_MEDIA = "application/vnd.github+json"
"""The answer GitHub's API gives by default: JSON."""
RAW_MEDIA = "application/vnd.github.raw+json"
"""The answer a file's contents come as, whole, up to GitHub's 100 MB."""
_ISSUES = ("issues", "Issues read and write")
_FILES = ("attached files", "Contents read and write")
"""What a refused call couldn't use, and the permission the token then needs."""

_REPO_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?")
_META = re.compile(r"\s*<!-- lantern v=([0-9]+) (\{[^>]*\}) -->\s*\Z")
_MARK = re.compile(r"<!-- lantern ([a-z]+(?:=[^\s>]+)?(?: [a-z]+(?:=[^\s>]+)?)*) -->[ \t]*\r?\n?")
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')

type _Json = dict[str, object]


def repo_of(url: str) -> str | None:
    """The ``owner/name`` of a GitHub repo from its URL, ``https://github.com/<owner>/<name>.git``.

    Args:
        url: The notes repo's URL.

    Returns:
        ``owner/name``; None for a repo that isn't on GitHub (a local one, for one).
    """
    found = _REPO_URL.fullmatch(url.strip())
    return None if found is None else f"{found.group(1)}/{found.group(2)}"


def project_label(project: str) -> str:
    """The label naming a project's threads."""
    return f"{PROJECT_LABEL}{project}"


@dataclass(frozen=True)
class _Answer:
    status: int
    headers: Headers
    data: object
    raw: bytes


class GitHub:
    """Threads in one GitHub repo, through the REST API (implements :class:`~lantern.forge.base.Forge`)."""

    def __init__(
        self,
        repo: str,
        token: str | None,
        *,
        api: str = API,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Nothing is asked of GitHub until a call needs it.

        Args:
            repo: The notes repo, ``owner/name`` (:func:`repo_of`).
            token: The token, sent as a ``Bearer`` header to ``api`` only; None sends none.
            api: The API's address.
            clock: Gives the time, in UTC, for a limit GitHub states in seconds.
        """
        self.repo = repo
        self._token = token
        self._api = api.rstrip("/")
        self._now = clock
        self._labels: set[str] = set()  # the labels known to exist
        self._files_branch = False  # known to exist
        self._files_lock = threading.Lock()  # GitHub fails commits to one branch made at once

    def setup(self) -> None:
        """Make the ``lantern`` label, if the repo doesn't have it."""
        self._ensure_label(LABEL)

    def threads(self, project: str | None) -> list[Thread]:
        """Every thread, open and closed, on a project's notes, or on every project's for None."""
        label = LABEL if project is None else project_label(project)
        found = []
        for issue in self._pages(f"/issues?labels={label}&state=all&sort=created&direction=asc"):
            thread = self._thread(issue)
            if thread is not None:
                found.append(thread)
        return found

    def thread(self, number: int) -> Thread:
        """One thread; raises :class:`NotFoundError` when no Lantern thread has that number."""
        answer = self._send("GET", f"/issues/{number}", accept=_GONE)
        thread = None if answer.status in _GONE else self._thread(_object(answer.data))
        if thread is None:
            raise self._not_found(number)
        return thread

    def create(self, meta: ThreadMeta, body: str) -> Thread:
        """Start a thread, labelled ``lantern`` and its project's label, made first if missing."""
        labels = [LABEL, project_label(meta.project)]
        for label in labels:
            self._ensure_label(label)
        issue = {"title": _title(meta), "body": _issue_body(meta, body), "labels": labels}
        thread = self._thread(_object(self._send("POST", "/issues", issue).data))
        if thread is None:
            raise ForgeError(f"GitHub didn't keep the thread's passage in {self.repo}: try again")
        return thread

    def add_message(self, number: int, body: str, author: str) -> Message:
        """Add a message to a thread, open or closed, as ``author`` (:data:`AUTHOR`)."""
        if (problem := author_problem(author)) is not None:
            raise ValueError(f"{author!r} can't be a message's author: {problem}")
        comment = _object(self._comment(number, f"<!-- lantern author={author} -->\n{body}").data)
        return Message(author, body, _time(comment, "created_at"))

    def close(self, number: int, closure: Closure) -> Thread:
        """Close a thread, with a comment saying how."""
        self._comment(number, _closure_comment(closure))
        self._set_state(number, {"state": "closed", "state_reason": "completed"})
        return self.thread(number)

    def reopen(self, number: int) -> None:
        """Open a closed thread again."""
        self._set_state(number, {"state": "open"})

    def add_file(self, name: str, data: bytes) -> None:
        """Commit a file to the ``attachments`` branch, made first if missing; a file kept already is left as it is."""
        path = _file_path(name, ref=False)
        with self._files_lock:
            self._ensure_files_branch()
            content = base64.b64encode(data).decode()
            added = {"message": f"Attach {name}", "content": content, "branch": FILES_BRANCH}
            answer = self._send("PUT", path, added, accept={409, 422}, need=_FILES)
            if answer.status in {409, 422} and not self._has_file(name):  # 422: it is there already
                raise ForgeError(f"GitHub didn't keep the file {name}{_said(answer.data)}: try again")

    def file(self, name: str) -> bytes:
        """A file on the ``attachments`` branch; raises :class:`NotFoundError` when there is none."""
        answer = self._send("GET", _file_path(name), accept={404}, media=RAW_MEDIA, need=_FILES)
        if answer.status == 404:
            raise NotFoundError(f"no file {name} attached to a thread in {self.repo}")
        return answer.raw

    def health(self) -> Health:
        """Check that the repo can be read, and report when the token expires."""
        return Health(_expiry(self._send("GET", "").headers.get(EXPIRY_HEADER)))

    # ── issues and comments ──────────────────────────────────────────────────

    def _thread(self, issue: _Json) -> Thread | None:
        """The thread an issue holds; None for an issue that isn't one (or is a pull request)."""
        if "pull_request" in issue:
            return None
        read = _read_issue_body(str(issue.get("body") or ""))
        if read is None:
            return None
        meta, question = read
        number = issue.get("number")
        if not isinstance(number, int):
            raise ForgeError(f"GitHub gave an issue's number as {number!r}: try again")
        comments = list(self._pages(f"/issues/{number}/comments")) if issue.get("comments") else []
        messages = [Message(READER, question, _time(issue, "created_at"))]
        closure: Closure | None = None  # the closure a mark states, while no message follows it
        for comment in comments:
            mark, text = _read_comment(str(comment.get("body") or ""))
            if (how := _closure_of(mark, text)) is not None:
                closure = how
                continue
            author = mark.get("author") or READER
            messages.append(Message(READER if author_problem(author) else author, text, _time(comment, "created_at")))
            closure = None
        if issue.get("state") == "open":
            return Thread(number, meta, tuple(messages))
        return Thread(number, meta, tuple(messages), closure or Closure(how="done"))

    def _comment(self, number: int, body: str) -> _Answer:
        answer = self._send("POST", f"/issues/{number}/comments", {"body": body}, accept=_GONE)
        if answer.status in _GONE:
            raise self._not_found(number)
        return answer

    def _set_state(self, number: int, state: _Json) -> None:
        if self._send("PATCH", f"/issues/{number}", state, accept=_GONE).status in _GONE:
            raise self._not_found(number)

    def _not_found(self, number: int) -> NotFoundError:
        return NotFoundError(f"no Lantern thread #{number} in {self.repo}")

    def _ensure_label(self, name: str) -> None:
        if name in self._labels:
            return
        if len(name) > LABEL_MAX:
            longest = LABEL_MAX - len(PROJECT_LABEL)
            raise ForgeError(
                f"GitHub labels hold at most {LABEL_MAX} characters, too few for {name!r}: threads need a project "
                f"name of at most {longest} characters in lantern.yaml"
            )
        if self._send("GET", f"/labels/{name}", accept={404}).status == 404:
            color = "f2c14e" if name == LABEL else "c5def5"
            label = {"name": name, "color": color, "description": "A Lantern thread"}
            made = self._send("POST", "/labels", label, accept={422})
            if made.status == 422 and not _already_exists(made.data):  # else made meanwhile, by another call
                raise ForgeError(f"GitHub refused to make the label {name!r}{_said(made.data)}")
        self._labels.add(name)

    def _has_file(self, name: str) -> bool:
        return self._send("GET", _file_path(name), accept={404}, need=_FILES).status != 404

    def _ensure_files_branch(self) -> None:
        """Make the ``attachments`` branch, holding only its README, unless it is there."""
        if self._files_branch:
            return
        if self._send("GET", f"/git/ref/heads/{FILES_BRANCH}", accept={404}, need=_FILES).status == 404:
            readme = {"path": "README.md", "mode": "100644", "type": "blob", "content": FILES_README}
            tree = _object(self._send("POST", "/git/trees", {"tree": [readme]}, need=_FILES).data)
            first = {"message": "Files attached to Lantern threads", "tree": tree.get("sha"), "parents": []}
            commit = _object(self._send("POST", "/git/commits", first, need=_FILES).data)
            branch = {"ref": f"refs/heads/{FILES_BRANCH}", "sha": commit.get("sha")}
            made = self._send("POST", "/git/refs", branch, accept={422}, need=_FILES)
            if made.status == 422 and "already exists" not in _said(
                made.data
            ):  # else made meanwhile (its 422 has only a message)
                raise ForgeError(f"GitHub refused to make the branch {FILES_BRANCH}{_said(made.data)}")
        self._files_branch = True

    def _pages(self, path: str) -> list[_Json]:
        """Every item of a list, following GitHub's pages."""
        items: list[_Json] = []
        url: str | None = f"{self._api}/repos/{self.repo}{path}{'&' if '?' in path else '?'}per_page={PAGE_SIZE}"
        while url is not None:
            answer = self._send("GET", url)
            if not isinstance(answer.data, list):
                raise ForgeError(f"GitHub answered {path} with something other than a list: try again")
            items.extend(_object(item) for item in answer.data)
            found = _NEXT.search(answer.headers.get("Link") or "")
            url = found.group(1) if found is not None and found.group(1).startswith(self._api + "/") else None
        return items

    # ── HTTP ─────────────────────────────────────────────────────────────────

    def _send(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        *,
        accept: AbstractSet[int] = frozenset(),
        media: str = JSON_MEDIA,
        need: tuple[str, str] = _ISSUES,
    ) -> _Answer:
        """Ask the API; ``path`` is under the repo, or a full URL GitHub gave for the next page.

        ``media`` is the answer asked for; ``need`` names what the call uses, and the permission it takes,
        for the error when GitHub refuses the token.

        Raises:
            RateLimitedError: GitHub's rate limit is reached.
            AuthFailedError: GitHub refused the token, or can't see the repo with it.
            ForgeError: GitHub can't be reached, or failed.
        """
        url = path if path.startswith(self._api + "/") else f"{self._api}/repos/{self.repo}{path}"
        headers = {
            "Accept": media,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"lantern/{VERSION}",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 - the API's own https address, or a test's
        try:
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - as above
                    status, answer_headers, text = response.status, response.headers, response.read()
            except urllib.error.HTTPError as refused:
                with refused:  # its body is read here, so a cut-off one is caught below
                    status, answer_headers, text = refused.code, refused.headers, refused.read()
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as problem:
            reason = getattr(problem, "reason", problem)
            raise ForgeError(f"GitHub can't be reached ({reason}): check the network, then try again") from None
        try:
            parsed: object = json.loads(text) if text else None
        except ValueError:
            parsed = None
        if status < 300 or status in accept:
            return _Answer(status, answer_headers, parsed, text)
        raise self._refusal(status, answer_headers, parsed, need)

    def _refusal(self, status: int, headers: Headers, data: object, need: tuple[str, str]) -> ForgeError:
        said = _said(data)
        if status in {403, 429}:
            if headers.get("x-ratelimit-remaining") == "0" and (reset := headers.get("x-ratelimit-reset")):
                return RateLimitedError(f"GitHub's rate limit is reached{said}", _from_epoch(reset, self._now()))
            if (wait := headers.get("retry-after")) is not None:
                seconds = int(wait) if wait.isascii() and wait.isdigit() else 60
                return RateLimitedError(f"GitHub asks to slow down{said}", self._now() + timedelta(seconds=seconds))
        if status == 401:
            return AuthFailedError(f"GitHub refused the token (expired or revoked){said}")
        if status in {403, 404}:
            what, permission = need
            return AuthFailedError(
                f"the token can't use the {what} of {self.repo}{said}: give it {permission} on that repo"
            )
        return ForgeError(f"GitHub answered {status}{said}: try again later")


# ── what an issue and its comments hold ──────────────────────────────────────


def _file_path(name: str, *, ref: bool = True) -> str:
    """The API's path of a file on the ``attachments`` branch; with ``ref``, asking for it on that branch."""
    if attachments.kind_named(name) is None:
        raise ValueError(f"{name!r} isn't an attached file's name")
    return f"/contents/{name}" + (f"?ref={FILES_BRANCH}" if ref else "")


def _title(meta: ThreadMeta) -> str:
    quote = meta.quote if len(meta.quote) <= TITLE_QUOTE_CHARS else meta.quote[:TITLE_QUOTE_CHARS].rstrip() + "…"
    return f'{meta.page}: "{quote}"'


def _issue_body(meta: ThreadMeta, question: str) -> str:
    """The question, then the passage in a hidden block; ``<`` and ``>`` escaped, so nothing ends it early."""
    record = {key: value for key, value in asdict(meta).items() if key != "v"}
    text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<", "\\u003c").replace(">", "\\u003e")
    return f"{question}\n\n<!-- lantern v={meta.v} {text} -->\n"


def _read_issue_body(body: str) -> tuple[ThreadMeta, str] | None:
    """The passage and the question an issue's body holds; None without a valid hidden block."""
    found = _META.search(body)
    if found is None:
        return None
    try:
        record = json.loads(found.group(2))
    except ValueError:
        return None
    names = [field.name for field in fields(ThreadMeta) if field.name != "v"]
    if not isinstance(record, dict) or not all(isinstance(record.get(name), str) for name in names):
        return None
    values = cast(Mapping[str, str], record)
    meta = ThreadMeta(**{name: values[name] for name in names}, v=int(found.group(1)))
    return meta, body[: found.start()].strip()


def _read_comment(body: str) -> tuple[dict[str, str], str]:
    """A comment's mark, as names and values (a bare name has an empty value), and its text."""
    found = _MARK.match(body)
    if found is None:
        return {}, body.strip()
    mark = dict(part.partition("=")[::2] for part in found.group(1).split(" "))
    return mark, body[found.end() :].strip()


def _closure_comment(closure: Closure) -> str:
    if closure.how == "done":
        return "<!-- lantern close=done -->\nClosed: done."
    if closure.commit is not None:
        if COMMIT.fullmatch(closure.commit) is None:
            raise ValueError(f"{closure.commit!r} isn't a commit id")
        return f"<!-- lantern close=resolved commit={closure.commit} -->\nResolved: updated in {closure.commit}."
    return f"<!-- lantern close=resolved note -->\n{closure.note or ''}"


def _closure_of(mark: Mapping[str, str], text: str) -> Closure | None:
    """The closure a comment's mark states; None for a message."""
    match mark.get("close"):
        case "done":
            return Closure(how="done")
        case "resolved" if COMMIT.fullmatch(mark.get("commit", "")):
            return Closure(how="resolved", commit=mark["commit"])
        case "resolved" if "note" in mark:
            return Closure(how="resolved", note=text)
        case _:
            return None


def _said(data: object) -> str:
    """What GitHub's answer says went wrong, as ``: <message>``; empty when it says nothing."""
    said = data.get("message") if isinstance(data, dict) else None
    return f": {said}" if isinstance(said, str) and said else ""


def _already_exists(data: object) -> bool:
    """True when GitHub's 422 says the thing to make exists already."""
    errors = data.get("errors") if isinstance(data, dict) else None
    return isinstance(errors, list) and any(isinstance(e, dict) and e.get("code") == "already_exists" for e in errors)


def _object(item: object) -> _Json:
    if not isinstance(item, dict):
        raise ForgeError("GitHub answered with something other than an object: try again")
    return cast(_Json, item)


def _time(item: _Json, name: str) -> datetime:
    value = item.get(name)
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        raise ForgeError(f"GitHub gave {name} as {value!r}, which isn't a time: try again") from None
    return when.astimezone(UTC) if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _from_epoch(seconds: str, now: datetime) -> datetime:
    try:
        return datetime.fromtimestamp(int(seconds), UTC)
    except ValueError, OverflowError, OSError:  # not a number, or not a time
        return now + timedelta(minutes=1)


def _expiry(value: str | None) -> datetime | None:
    """When the token expires, from GitHub's header (``2027-01-31 12:00:00 UTC``); None without one."""
    if not value:
        return None
    text = value.strip().replace(" UTC", " +0000")
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S %z").astimezone(UTC)
    except ValueError:
        raise ForgeError(f"GitHub gave the token's expiry as {value!r}, which can't be read") from None
