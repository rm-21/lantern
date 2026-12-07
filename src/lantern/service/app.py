"""The web service: the built site, the threads API and ``/api/status``, with the build loop beside it (DESIGN.md §8).

It uses the standard library's threaded HTTP server: one reader, on the tailnet, behind Caddy.
Every response carries the security headers of :mod:`lantern.service.headers`, and ``Cache-Control:
no-cache``: a browser asks again before it reuses anything, so a phone shows a new build as soon as a
desktop does. A file goes with an ``ETag`` of its bytes, so asking again costs a ``304`` when nothing
changed. While the newest
commit fails to build, every page shows a banner saying the site is behind, and why.

The threads API takes JSON, and writes only from the site's own pages: each needs ``X-Lantern: 1``
and the site's ``Origin``. Message text goes out as cleaned HTML (:mod:`lantern.service.render_md`).
A file to attach is sent as its own bytes, with its type, under the same rules; files are served
back under their names, an image to be shown, any other kind only as a download.
"""

import hashlib
import html
import importlib.util
import json
import logging
import math
import mimetypes
import re
import signal
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from urllib.parse import parse_qs, quote, unquote, urlsplit

from lantern import VERSION, attachments, auth, git_repo
from lantern.check import load_manifest
from lantern.forge import github
from lantern.forge.base import Message, Thread
from lantern.service import build_loop, threads
from lantern.service.headers import SECURITY_HEADERS

HOST = "127.0.0.1"
PORT = 8080
DATA_DIR = Path("/data")
REPO_URL_ENV = "LANTERN_REPO_URL"
SITE_URL_ENV = "LANTERN_SITE_URL"
"""The site's address: writes to threads are taken only from its pages."""
NO_FORGE = "this service has no forge"
"""Why threads are off, when nothing more precise is known."""
BACKUP_DIR = "backup"
"""The folder, in the data folder, of the daily export of every thread (DESIGN.md §8.4)."""
FILES_DIR = "files"
"""The folder, in the data folder, of the copies of files attached to threads (DESIGN.md §8.5)."""
API_PREFIX = "/api/"
STATUS_PATH = f"{API_PREFIX}status"
THREADS_PATH = f"{API_PREFIX}threads"
FILES_PATH = attachments.URL_PREFIX.rstrip("/")
WRITE_HEADER = "X-Lantern"
"""The header every write carries; a page of another site can't send it without asking first."""
WRITE_HEADER_VALUE = "1"
REQUEST_BYTES = 16 * 1024
"""The largest request body the API reads."""
READ_SECONDS = 10.0
"""How long a read from a client may wait: one that stops sending, or stays idle, is let go."""
JSON = "application/json"
CACHE_CONTROL = "no-cache"
"""Sent on every response: keep a copy, but ask whether it is still current before using it."""
INDEX_FILE = "index.html"
NOT_FOUND_FILE = "404.html"

_TEXT_TYPES = re.compile(r"text/.*|application/(json|javascript|xml)|image/svg\+xml")
"""Content types sent with ``charset=utf-8``."""
_BODY_TAG = re.compile(rb"<body(?![\w-])[^>]*>", re.IGNORECASE)
_THREAD_WRITE = re.compile(rf"{THREADS_PATH}/([1-9][0-9]{{0,9}})/(messages|close)")
"""A write to one thread: its number, then what to do."""
_ERROR_STATUS: dict[type[threads.ThreadsError], HTTPStatus] = {
    threads.InvalidRequestError: HTTPStatus.BAD_REQUEST,
    threads.NoSuchNoteError: HTTPStatus.NOT_FOUND,
    threads.NoSuchThreadError: HTTPStatus.NOT_FOUND,
    threads.NoSuchFileError: HTTPStatus.NOT_FOUND,
    threads.TooManyWritesError: HTTPStatus.TOO_MANY_REQUESTS,
    threads.UnavailableError: HTTPStatus.SERVICE_UNAVAILABLE,
}
"""The answer each kind of threads error gets; a test checks that every kind has one."""

_log = logging.getLogger(__name__)


class ServiceError(Exception):
    """The service can't start; the message says what to fix."""


def status_document(status: build_loop.Status, now: datetime, health: threads.Health | None) -> dict[str, object]:
    """The ``/api/status`` document (DESIGN.md §8.1); fields are only ever added.

    Args:
        status: What the build loop knows.
        now: The time, for judging staleness.
        health: What the threads know; None when the service has no threads.

    Returns:
        The document, ready for JSON.
    """
    return {
        "version": VERSION,
        "commit": status.commit,
        "built_at": _time(status.built_at),
        "last_fetch_at": _time(status.last_fetch_at),
        "next_fetch_at": _time(status.next_fetch_at),
        "ok": status.ok,
        "stale": status.stale(now),
        "error": status.error,
        "threads_ok": health is not None and health.ok,
        "token_expires_at": None if health is None else _time(health.token_expires_at),
        "token_expires_soon": health is not None and health.token_expires_soon,
    }


def thread_document(thread: Thread) -> dict[str, object]:
    """A thread as the API sends it: the passage it is about, how it was closed, and its messages as HTML.

    Args:
        thread: The thread.

    Returns:
        The document, ready for JSON.
    """
    return {
        "number": thread.number,
        **asdict(thread.meta),
        "open": thread.open,
        "closure": None if thread.closure is None else asdict(thread.closure),
        "messages": [message_document(message) for message in thread.messages],
    }


def message_document(message: Message) -> dict[str, object]:
    """A message as the API sends it, its text rendered to safe HTML.

    Args:
        message: The message.

    Returns:
        The document, ready for JSON.
    """
    # render_md needs the serve extra; importing it here keeps the CLI, which imports this module, working without it
    from lantern.service.render_md import message_html

    return {"author": message.author, "html": message_html(message.body), "created_at": _time(message.created_at)}


def _time(when: datetime | None) -> str | None:
    return None if when is None else when.isoformat(timespec="seconds")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        builder: build_loop.Builder,
        api: threads.Threads | None,
        origin: str | None,
        threads_off: str,
    ) -> None:
        super().__init__(address, _Handler)
        self.builder = builder
        self.threads = api
        self.origin = origin
        self.threads_off = threads_off


@dataclass(frozen=True)
class _File:
    """A file attached to a thread, as an API call answers it."""

    name: str
    kind: attachments.Kind
    data: bytes


class _ApiError(Exception):
    """A request the API refuses before it reaches the threads."""

    def __init__(self, code: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.code = code


class _Handler(BaseHTTPRequestHandler):
    server_version = "lantern"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = READ_SECONDS

    def do_GET(self) -> None:
        self._respond(send_body=True)

    def do_HEAD(self) -> None:
        self._respond(send_body=False)

    def do_POST(self) -> None:
        self.close_connection = True  # one write per connection: a refused write's body is never read
        server = self._server()
        url = urlsplit(self.path)
        if url.path == FILES_PATH:
            self._answer(lambda api: self._add_file(api, server.origin), send_body=True)
            return
        write = _THREAD_WRITE.fullmatch(url.path)
        if url.path != THREADS_PATH and write is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"no such API: {url.path}"}, send_body=True)
            return
        self._answer(lambda api: self._write(api, server.origin, write), send_body=True)

    def end_headers(self) -> None:
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Cache-Control", CACHE_CONTROL)
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        _log.info("%s %s", self.address_string(), format % args)

    def _server(self) -> _Server:
        if not isinstance(self.server, _Server):
            raise TypeError("the handler serves only the server make_server makes")
        return self.server

    def _respond(self, *, send_body: bool) -> None:
        server = self._server()
        builder = server.builder
        status = builder.status()
        url = urlsplit(self.path)
        if url.path == STATUS_PATH:
            health = None if server.threads is None else server.threads.health()
            self._send_json(HTTPStatus.OK, status_document(status, builder.now(), health), send_body=send_body)
            return
        if url.path == THREADS_PATH:
            self._answer(lambda api: _note_threads(api, url.query), send_body=send_body)
            return
        if url.path.startswith(attachments.URL_PREFIX):
            name = url.path.removeprefix(attachments.URL_PREFIX)
            if attachments.kind_named(name) is not None and _matches(
                self.headers.get("If-None-Match"), _file_tag(name)
            ):
                self.send_response(HTTPStatus.NOT_MODIFIED)  # named by its contents, a file never changes
                self.send_header("ETag", _file_tag(name))
                self.end_headers()
                return
            self._answer(lambda api: _File(name, *api.file(name)), send_body=send_body)
            return
        if url.path.startswith(API_PREFIX):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"no such API: {url.path}"}, send_body=send_body)
            return
        site = builder.site()
        if site is None:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, "text/html", _placeholder(status), send_body=send_body)
            return
        parts = _parts(url.path)
        target = None if parts is None else site.joinpath(*parts)
        # ty needs the parts check: it can't tell that parts is set whenever target is
        if parts is not None and target is not None and target.is_dir() and not url.path.endswith("/"):
            location = "/" + "".join(f"{quote(part)}/" for part in parts) + (f"?{url.query}" if url.query else "")
            self._send(HTTPStatus.MOVED_PERMANENTLY, "text/plain", b"", send_body=send_body, location=location)
            return
        if target is not None and target.is_dir():
            target /= INDEX_FILE
        elif url.path.endswith("/"):
            target = None  # a file is never a folder: its relative links would break
        if target is None or not target.is_file() or not target.resolve().is_relative_to(site):
            missing = site / NOT_FOUND_FILE
            body, kind = (missing.read_bytes(), "text/html") if missing.is_file() else (b"Not found\n", "text/plain")
            self._send(HTTPStatus.NOT_FOUND, kind, _with_banner(body, kind, status), send_body=send_body)
            return
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        body = _with_banner(target.read_bytes(), kind, status)
        etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
        if _matches(self.headers.get("If-None-Match"), etag):
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        self._send(HTTPStatus.OK, kind, body, send_body=send_body, etag=etag)

    def _answer(self, call: Callable[[threads.Threads], dict[str, object] | _File], *, send_body: bool) -> None:
        """Answer an API request with what ``call`` returns, or with the error that stopped it."""
        server = self._server()
        api = server.threads
        retry_at = None
        try:
            if api is None:
                raise _ApiError(HTTPStatus.SERVICE_UNAVAILABLE, server.threads_off)
            document = call(api)
        except _ApiError as problem:
            code, message = problem.code, str(problem)
        except threads.ThreadsError as problem:
            code = next(status for kind, status in _ERROR_STATUS.items() if isinstance(problem, kind))
            message, retry_at = str(problem), problem.retry_at
        except Exception:  # a request must get an answer, whatever went wrong
            _log.exception("unexpected error answering %s %s", self.command, urlsplit(self.path).path)
            code, message = HTTPStatus.INTERNAL_SERVER_ERROR, "the service failed: see its log"
        else:
            # outside the try: a client that has gone isn't a failure to answer
            if isinstance(document, _File):
                self._send_file(document, send_body=send_body)
            else:
                self._send_json(HTTPStatus.OK, document, send_body=send_body)
            return
        wait = (
            None if retry_at is None else max(1, math.ceil((retry_at - self._server().builder.now()).total_seconds()))
        )
        self._send_json(code, {"error": message}, send_body=send_body, retry_after=wait)

    def _write(self, api: threads.Threads, origin: str | None, write: re.Match[str] | None) -> dict[str, object]:
        """Check that a write comes from the site's own page, read its JSON, and do it."""
        self._check_writer(origin)
        document = self._read_json()
        if write is None:
            new = threads.NewThread(**{field.name: _text(document, field.name) for field in fields(threads.NewThread)})
            return thread_document(api.create(new))
        number = int(write[1])
        if write[2] == "messages":
            return message_document(api.add_message(number, _text(document, "body")))
        return thread_document(api.close(number))

    def _add_file(self, api: threads.Threads, origin: str | None) -> dict[str, object]:
        """``POST /api/files``: keep the file the body holds, sent as its type; answer its name and address."""
        self._check_writer(origin)
        sent_as = self.headers.get("Content-Type") or ""
        kind = attachments.kind_of(sent_as)
        if kind is None:
            raise _ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, attachments.not_taken(sent_as))
        name = api.add_file(kind, self._read_body(attachments.FILE_BYTES, attachments.TOO_LARGE))
        return {"name": name, "url": attachments.url(name)}

    def _check_writer(self, origin: str | None) -> None:
        """Refuse a write that doesn't come from the site's own page."""
        if self.headers.get(WRITE_HEADER) != WRITE_HEADER_VALUE:
            raise _ApiError(HTTPStatus.FORBIDDEN, f"a write needs the header {WRITE_HEADER}: {WRITE_HEADER_VALUE}")
        if origin is None or self.headers.get("Origin") != origin:
            raise _ApiError(HTTPStatus.FORBIDDEN, "writes are taken only from the site's own pages")

    def _read_body(self, most: int, too_large: str) -> bytes:
        """The request's body, at most ``most`` bytes, sent with its length; ``too_large`` refuses a longer one."""
        length = self.headers.get("Content-Length")
        if length is None or not (length.isascii() and length.isdigit()) or self.headers.get("Transfer-Encoding"):
            raise _ApiError(HTTPStatus.LENGTH_REQUIRED, "send the request with its Content-Length")
        if len(length) > len(str(most)) or int(length) > most:
            raise _ApiError(HTTPStatus.CONTENT_TOO_LARGE, too_large)
        try:
            return self.rfile.read(int(length))
        except TimeoutError:
            raise _ApiError(HTTPStatus.REQUEST_TIMEOUT, "the request's body stopped arriving: send it whole") from None

    def _read_json(self) -> dict[str, object]:
        """The request's body: a JSON object of at most ``REQUEST_BYTES``."""
        kind = (self.headers.get("Content-Type") or "").partition(";")[0].strip().lower()
        if kind != JSON:
            raise _ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, f"send the request as {JSON}")
        body = self._read_body(REQUEST_BYTES, f"the request is over {REQUEST_BYTES // 1024} KB")
        try:
            document = json.loads(body)
        except ValueError:
            raise _ApiError(HTTPStatus.BAD_REQUEST, "the request isn't JSON") from None
        if not isinstance(document, dict):
            raise _ApiError(HTTPStatus.BAD_REQUEST, "the request must be a JSON object")
        return document

    def _send_file(self, file: _File, *, send_body: bool) -> None:
        """Send a file: an image to be shown; any other kind only as a download. Nothing in it may run."""
        shown = "inline" if file.kind.shown else "attachment"
        headers = {"Content-Disposition": f'{shown}; filename="{file.name}"', "Content-Security-Policy": "sandbox"}
        self._send(
            HTTPStatus.OK,
            file.kind.media_type,
            file.data,
            send_body=send_body,
            etag=_file_tag(file.name),
            headers=headers,
        )

    def _send_json(
        self, code: HTTPStatus, document: Mapping[str, object], *, send_body: bool, retry_after: int | None = None
    ) -> None:
        self._send(code, JSON, json.dumps(document).encode(), send_body=send_body, retry_after=retry_after)

    def _send(
        self,
        code: HTTPStatus,
        kind: str,
        body: bytes,
        *,
        send_body: bool,
        location: str | None = None,
        retry_after: int | None = None,
        etag: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8" if _TEXT_TYPES.fullmatch(kind) else kind)
        self.send_header("Content-Length", str(len(body)))
        if location is not None:
            self.send_header("Location", location)
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        if etag is not None:
            self.send_header("ETag", etag)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if send_body:
            self.wfile.write(body)


def _matches(if_none_match: str | None, etag: str) -> bool:
    """Whether a request's ``If-None-Match`` names the file's tag, or any (``*``); weak tags compare by value."""
    tags = {tag.strip().removeprefix("W/") for tag in (if_none_match or "").split(",")}
    return etag in tags or "*" in tags


def _file_tag(name: str) -> str:
    """A file's ``ETag``: its name, which is its contents' hash."""
    return f'"{name}"'


def _note_threads(api: threads.Threads, query: str) -> dict[str, object]:
    """``GET /api/threads?note=<project>/<id>``: the note's threads, open and closed."""
    notes = parse_qs(query).get("note", [])
    if len(notes) != 1:
        raise _ApiError(HTTPStatus.BAD_REQUEST, "name one note: ?note=<project>/<id>")
    return {"threads": [thread_document(thread) for thread in api.for_note(notes[0])]}


def _text(document: Mapping[str, object], name: str) -> str:
    """A text field of a request; refused when missing or not text."""
    value = document.get(name)
    if not isinstance(value, str):
        raise _ApiError(HTTPStatus.BAD_REQUEST, f"the request needs {name}, as text")
    try:
        value.encode()
    except UnicodeEncodeError:  # JSON can spell half of a pair, which no text holds
        raise _ApiError(
            HTTPStatus.BAD_REQUEST, f"the request's {name} isn't valid text: it holds a lone surrogate"
        ) from None
    return value


def _parts(path: str) -> list[str] | None:
    """The folders and file a URL path names, or None when it names something outside the site."""
    name = unquote(path)
    parts = [part for part in name.split("/") if part]
    if "\0" in name or any(part in {".", ".."} for part in parts):
        return None
    return parts


def _with_banner(body: bytes, kind: str, status: build_loop.Status) -> bytes:
    """An HTML page with the "site is behind" banner after its ``<body>`` tag, while the newest build fails."""
    if kind != "text/html" or status.build_error is None:
        return body
    banner = (
        '<div class="lt-banner" role="alert" style="padding:.75em 1em;background:#fde68a;color:#1c1917">'
        "<strong>This site is behind:</strong> the newest notes failed to build."
        f'<pre style="white-space:pre-wrap;margin:.5em 0 0">{html.escape(status.build_error)}</pre></div>'
    ).encode()
    tag = _BODY_TAG.search(body)
    return body if tag is None else body[: tag.end()] + banner + body[tag.end() :]


def _placeholder(status: build_loop.Status) -> bytes:
    """The page shown before the first good build."""
    if status.error is None:
        message = "<p>Lantern is building the site. Reload in a minute.</p>"
    else:
        # one short line for any reader; what git said stays in /api/status, for whoever runs the service
        why = "the newest notes failed to build" if status.build_error else "the notes repo can't be fetched"
        message = (
            f'<p>Lantern has no site yet: {why}. The details are in <a href="{STATUS_PATH}">{STATUS_PATH}</a>.</p>'
        )
    return f"<!DOCTYPE html>\n<title>Lantern</title>\n<h1>Lantern</h1>\n{message}\n".encode()


def make_server(
    builder: build_loop.Builder,
    host: str,
    port: int,
    *,
    api: threads.Threads | None = None,
    origin: str | None = None,
    threads_off: str = NO_FORGE,
) -> ThreadingHTTPServer:
    """Make the HTTP server; it starts serving when ``serve_forever`` is called.

    Args:
        builder: The build loop whose site and status it serves.
        host: The address to listen on.
        port: The port; 0 picks a free one.
        api: The threads the API serves; without them, it answers that threads are unavailable.
        origin: The site's origin (``https://host``), the only one writes are taken from.
        threads_off: Without ``api``, why threads are off: the API's answer to every threads request.

    Returns:
        The server, already listening.
    """
    return _Server((host, port), builder, api, origin, threads_off)


def serve(*, data: Path, host: str, port: int, env: Mapping[str, str]) -> None:
    """Run the service until it is stopped (SIGTERM or Ctrl-C).

    Args:
        data: The data folder (DESIGN.md §15.1).
        host: The address to listen on.
        port: The port.
        env: The environment: ``LANTERN_REPO_URL``; ``LANTERN_SITE_URL``, without which threads are off; and
            ``LANTERN_TOKEN`` in place of the token file.

    Raises:
        ServiceError: When a setting is missing, the token file can't be read, Zensical isn't installed or
            the port can't be listened on.
        GitError: When git is missing or too old.
        OSError: When the data folder can't be made.
    """
    url = env.get(REPO_URL_ENV, "").strip()
    if not url:
        raise ServiceError(f"{REPO_URL_ENV} isn't set: set it to the notes repo's URL")
    if importlib.util.find_spec("zensical") is None:
        raise ServiceError("Zensical isn't installed: install lantern with its serve extra, lantern[serve]")
    try:
        token = auth.read_token(env, auth.SERVICE_TOKEN_FILE)
    except auth.AuthError:
        raise ServiceError(
            f"{auth.SERVICE_TOKEN_FILE} can't be read: mount it readable by the service, or set {auth.TOKEN_ENV}"
        ) from None
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(auth.RedactingFilter(token))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    git_repo.check_git_version()
    data.mkdir(parents=True, exist_ok=True)
    clone = git_repo.Clone(data / build_loop.REPO_DIR, url, token, env)
    builder = build_loop.Builder(data, clone, load_manifest())
    forge, origin, threads_off = _forge(url, env.get(SITE_URL_ENV, ""), token)
    api = None if forge is None else threads.Threads(forge, builder.served, builder.now, data / FILES_DIR)
    try:
        server = make_server(builder, host, port, api=api, origin=origin, threads_off=threads_off)
    except OSError as problem:
        raise ServiceError(
            f"can't listen on {host}:{port}: {problem.strerror}: stop what uses the port or pass another --port"
        ) from problem
    stop = threading.Event()
    threading.Thread(target=build_loop.run, args=(builder, stop), name="build", daemon=True).start()
    if forge is not None:
        upkeep = (forge, data / BACKUP_DIR, builder.now, stop)
        threading.Thread(target=threads.maintain, args=upkeep, name="threads", daemon=True).start()
    try:
        signal.signal(signal.SIGTERM, _stop)
        _log.info("serving %s on http://%s:%d", data, host, server.server_address[1])
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)  # a second SIGTERM while closing just ends the process
        stop.set()
        server.server_close()


def _forge(repo_url: str, site_url: str, token: str | None) -> tuple[github.GitHub | None, str | None, str]:
    """The forge threads are kept in, and the origin writes must come from; or None, None and why threads are off."""
    repo = github.repo_of(repo_url)
    if repo is None:
        off = f"the notes repo ({REPO_URL_ENV}) isn't on GitHub, where threads are kept"
    elif (origin := site_origin(site_url)) is None:
        off = f"set {SITE_URL_ENV} to the site's address (https://lantern.<domain>)"
    else:
        return github.GitHub(repo, token), origin, NO_FORGE
    _log.warning("threads are off: %s", off)
    return None, None, off


def site_origin(address: str) -> str | None:
    """The origin of the site's address (``https://host[:port]``), as a browser sends it; None if it isn't one.

    Args:
        address: The site's address, e.g. ``https://lantern.example.com/``.
    """
    try:
        parts = urlsplit(address.strip())
        parts.port  # noqa: B018 - reading it checks it is a number
    except ValueError:  # an unclosed "[", or a port that isn't a number
        return None
    plain = parts.username is None and not parts.query and not parts.fragment and parts.path in {"", "/"}
    if parts.scheme not in {"http", "https"} or not parts.hostname or not plain or " " in parts.hostname:
        return None
    default = {"http": 80, "https": 443}[parts.scheme]
    port = "" if parts.port in {None, default} else f":{parts.port}"  # a browser leaves the default port out
    host = parts.hostname if ":" not in parts.hostname else f"[{parts.hostname}]"
    return f"{parts.scheme}://{host}{port}"


def _stop(signum: int, frame: FrameType | None) -> None:
    """End ``serve_forever`` on SIGTERM; as process 1 in a container, Python would otherwise ignore it."""
    raise KeyboardInterrupt
