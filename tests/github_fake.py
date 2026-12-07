"""A stand-in for GitHub's REST API, on 127.0.0.1: the issues, comments, labels and files of one repo (DESIGN.md §13).

It answers only the calls ``forge/github.py`` makes, in the shapes GitHub documents, and records each
request, so tests see what was sent; it ignores ``state`` and ``sort`` on the issue list. ``refuse``
makes the next matching requests fail as GitHub would.
"""

import base64
import json
import re
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

REPO = "owner/lantern-notes"
TOKEN = "github_pat_test"  # noqa: S105 - a test's token, sent only to the fake
CREATED = "2026-12-03T10:00:00Z"


@dataclass
class Refusal:
    """An answer GitHub gives instead of the usual one."""

    status: int
    headers: dict[str, str] = field(default_factory=dict)
    message: str = "refused"
    times: int = 1
    errors: list[dict[str, str]] | None = None
    """GitHub's list of what failed, as a 422 gives it."""
    body: object = None
    """The whole JSON answer, in place of ``message`` and ``errors``: for an answer GitHub never gives."""


@dataclass
class Request:
    """A request the fake took."""

    method: str
    path: str
    query: dict[str, list[str]]
    body: object
    authorization: str | None


class FakeGitHub:
    """The repo's state, and what was asked of it."""

    def __init__(self) -> None:
        self.issues: dict[int, dict[str, object]] = {}
        self.comments: dict[int, list[dict[str, object]]] = {}
        self.labels: set[str] = set()
        self.branches: dict[str, dict[str, bytes]] = {}
        """Each branch but main, with its files."""
        self.media: list[str] = []
        """The ``Accept`` header of each request."""
        self.requests: list[Request] = []
        self.refusals: list[tuple[re.Pattern[str], Refusal]] = []
        self.headers: dict[str, str] = {}
        """Sent with every answer, e.g. the token's expiry."""
        self.page_size: int | None = None
        """Pages this long, whatever ``per_page`` asks; None takes ``per_page``."""
        self.base = ""
        self._next_comment = 1000
        self._trees: list[dict[str, bytes]] = []

    def refuse(self, pattern: str, refusal: Refusal) -> None:
        """Answer requests whose ``METHOD path`` matches ``pattern`` with ``refusal``, ``refusal.times`` times."""
        self.refusals.append((re.compile(pattern), refusal))

    def add_issue(
        self, body: str, *, labels: list[str], state: str = "open", extra: Mapping[str, object] | None = None
    ) -> int:
        """An issue as if written on GitHub; returns its number."""
        number = len(self.issues) + 1
        self.issues[number] = {
            "number": number,
            "title": f"issue {number}",
            "body": body,
            "labels": [{"name": name} for name in labels],
            "state": state,
            "created_at": CREATED,
            "comments": 0,
            **(extra or {}),
        }
        self.comments[number] = []
        return number

    def add_comment(self, number: int, body: str, created_at: str = CREATED) -> None:
        """A comment as if written on GitHub."""
        self._next_comment += 1
        self.comments[number].append({"id": self._next_comment, "body": body, "created_at": created_at})
        self.issues[number]["comments"] = len(self.comments[number])

    def answer(self, request: Request) -> tuple[int, object, dict[str, str]]:
        """The status, JSON body and headers GitHub would answer with."""
        self.requests.append(request)
        for index, (pattern, refusal) in enumerate(self.refusals):
            if pattern.fullmatch(f"{request.method} {request.path}"):
                refusal.times -= 1
                if refusal.times <= 0:
                    del self.refusals[index]
                said: dict[str, object] = {"message": refusal.message}
                if refusal.errors is not None:
                    said["errors"] = refusal.errors
                return refusal.status, said if refusal.body is None else refusal.body, refusal.headers
        prefix = f"/repos/{REPO}"
        if not request.path.startswith(prefix):
            return 404, {"message": "Not Found"}, {}
        path = request.path.removeprefix(prefix)
        body = request.body if isinstance(request.body, dict) else {}
        match request.method, path.strip("/").split("/"):
            case "GET", [""]:
                return 200, {"full_name": REPO}, {}
            case "GET", ["labels", name]:
                return (200, {"name": name}, {}) if name in self.labels else (404, {"message": "Not Found"}, {})
            case "POST", ["labels"]:
                if body["name"] in self.labels:
                    return 422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]}, {}
                self.labels.add(str(body["name"]))
                return 201, body, {}
            case "GET", ["issues"]:
                wanted = set(request.query.get("labels", [""])[0].split(","))
                found = [
                    issue
                    for issue in self.issues.values()
                    if wanted <= {str(label["name"]) for label in issue["labels"]}  # ty: ignore[not-iterable] - the fake's own shape
                ]
                return self._page(request, found)
            case "POST", ["issues"]:
                missing = [name for name in body.get("labels", []) if name not in self.labels]
                if missing:
                    raise AssertionError(f"GitHub would invent the labels {missing}: make them first")
                number = self.add_issue(str(body["body"]), labels=list(body["labels"]))
                self.issues[number]["title"] = body["title"]
                return 201, self.issues[number], {}
            case "GET", ["issues", number]:
                if int(number) not in self.issues:
                    return 404, {"message": "Not Found"}, {}
                return 200, self.issues[int(number)], {}
            case "PATCH", ["issues", number]:
                if int(number) not in self.issues:
                    return 404, {"message": "Not Found"}, {}
                self.issues[int(number)]["state"] = body["state"]
                return 200, self.issues[int(number)], {}
            case "GET", ["issues", number, "comments"]:
                return self._page(request, self.comments.get(int(number), []))
            case "GET", ["git", "ref", "heads", branch]:
                if branch not in self.branches:
                    return 404, {"message": "Not Found"}, {}
                return 200, {"ref": f"refs/heads/{branch}"}, {}
            case "POST", ["git", "trees"]:
                files = {str(item["path"]): str(item["content"]).encode() for item in body["tree"]}
                self._trees.append(files)
                return 201, {"sha": f"tree{len(self._trees) - 1}"}, {}
            case "POST", ["git", "commits"]:
                assert body["parents"] == [], "Lantern makes only a first commit"
                return 201, {"sha": f"commit-{body['tree']}"}, {}
            case "POST", ["git", "refs"]:
                branch = str(body["ref"]).removeprefix("refs/heads/")
                if branch in self.branches:
                    return 422, {"message": "Reference already exists"}, {}
                self.branches[branch] = self._trees[int(str(body["sha"]).removeprefix("commit-tree"))]
                return 201, {"ref": body["ref"]}, {}
            case "PUT", ["contents", name]:
                files = self.branches.get(str(body.get("branch")))
                if files is None:
                    return 404, {"message": "Branch not found"}, {}
                if name in files:
                    return 422, {"message": 'Invalid request.\n\n"sha" wasn\'t supplied.'}, {}
                files[name] = base64.b64decode(str(body["content"]))
                return 201, {"content": {"name": name}}, {}
            case "GET", ["contents", name]:
                data = self.branches.get(request.query.get("ref", ["main"])[0], {}).get(name)
                if data is None:
                    return 404, {"message": "Not Found"}, {}
                return 200, data, {}
            case "POST", ["issues", number, "comments"]:
                if int(number) not in self.issues:
                    return 404, {"message": "Not Found"}, {}
                self.add_comment(int(number), str(body["body"]), "2026-12-04T09:30:00Z")
                return 201, self.comments[int(number)][-1], {}
        return 404, {"message": "Not Found"}, {}

    def _page(self, request: Request, items: list[dict[str, object]]) -> tuple[int, object, dict[str, str]]:
        size = self.page_size or int(request.query.get("per_page", ["30"])[0])
        page = int(request.query.get("page", ["1"])[0])
        chunk = items[(page - 1) * size : page * size]
        headers = {}
        if page * size < len(items):
            query = {key: values[0] for key, values in request.query.items() if key != "page"}
            rest = "&".join(f"{key}={value}" for key, value in query.items())
            headers["Link"] = f'<{self.base}{request.path}?{rest}&page={page + 1}>; rel="next"'
        return 200, chunk, headers


class _Handler(BaseHTTPRequestHandler):
    def _handle(self) -> None:
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        request = Request(self.command, url.path, parse_qs(url.query), body, self.headers.get("Authorization"))
        github = self.server.github  # ty: ignore[missing-attribute] - always the fake's _Server
        github.media.append(self.headers.get("Accept") or "")
        status, document, headers = github.answer(request)
        data = document if isinstance(document, bytes) else json.dumps(document).encode()
        self.send_response(status)
        for name, value in {**github.headers, **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_PATCH(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def log_message(self, format: str, *args: object) -> None:
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, github: FakeGitHub) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.github = github


@contextmanager
def running() -> Generator[FakeGitHub]:
    """A fake GitHub listening on 127.0.0.1; its ``base`` is the API's address."""
    github = FakeGitHub()
    server = _Server(github)
    github.base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield github
    finally:
        server.shutdown()
        server.server_close()
