"""The web service: the built site and ``/api/status``, with the build loop in a thread beside it (DESIGN.md §8).

It uses the standard library's threaded HTTP server: one reader, on the tailnet, behind Caddy.
Every response carries the security headers of :mod:`lantern.service.headers`. While the newest
commit fails to build, every page shows a banner saying the site is behind, and why.
"""

import html
import importlib.util
import json
import logging
import mimetypes
import re
import signal
import threading
from collections.abc import Mapping
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from types import FrameType
from urllib.parse import quote, unquote, urlsplit

from lantern import auth, git_repo
from lantern.check import load_manifest
from lantern.service import build_loop
from lantern.service.headers import SECURITY_HEADERS

HOST = "127.0.0.1"
PORT = 8080
DATA_DIR = Path("/data")
REPO_URL_ENV = "LANTERN_REPO_URL"
API_PREFIX = "/api/"
STATUS_PATH = f"{API_PREFIX}status"
INDEX_FILE = "index.html"
NOT_FOUND_FILE = "404.html"

_TEXT_TYPES = re.compile(r"text/.*|application/(json|javascript|xml)|image/svg\+xml")
"""Content types sent with ``charset=utf-8``."""
_BODY_TAG = re.compile(rb"<body(?![\w-])[^>]*>", re.IGNORECASE)

_log = logging.getLogger(__name__)


class ServiceError(Exception):
    """The service can't start; the message says what to fix."""


def status_document(status: build_loop.Status, now: datetime) -> dict[str, object]:
    """The ``/api/status`` document (DESIGN.md §8.1); fields are only ever added.

    Args:
        status: What the build loop knows.
        now: The time, for judging staleness.

    Returns:
        The document, ready for JSON.
    """
    return {
        "version": version("lantern"),
        "commit": status.commit,
        "built_at": _time(status.built_at),
        "last_fetch_at": _time(status.last_fetch_at),
        "ok": status.ok,
        "stale": status.stale(now),
        "error": status.error,
    }


def _time(when: datetime | None) -> str | None:
    return None if when is None else when.isoformat(timespec="seconds")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], builder: build_loop.Builder) -> None:
        super().__init__(address, _Handler)
        self.builder = builder


class _Handler(BaseHTTPRequestHandler):
    server_version = "lantern"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self._respond(send_body=True)

    def do_HEAD(self) -> None:
        self._respond(send_body=False)

    def end_headers(self) -> None:
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        _log.info("%s %s", self.address_string(), format % args)

    def _respond(self, *, send_body: bool) -> None:
        if not isinstance(self.server, _Server):
            raise TypeError("the handler serves only the server make_server makes")
        builder = self.server.builder
        status = builder.status()
        url = urlsplit(self.path)
        if url.path == STATUS_PATH:
            document = status_document(status, builder.now())
            self._send(HTTPStatus.OK, "application/json", json.dumps(document).encode(), send_body=send_body)
            return
        if url.path.startswith(API_PREFIX):
            body = json.dumps({"error": f"no such API: {url.path}"}).encode()
            self._send(HTTPStatus.NOT_FOUND, "application/json", body, send_body=send_body)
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
        self._send(HTTPStatus.OK, kind, _with_banner(target.read_bytes(), kind, status), send_body=send_body)

    def _send(self, code: HTTPStatus, kind: str, body: bytes, *, send_body: bool, location: str | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8" if _TEXT_TYPES.fullmatch(kind) else kind)
        self.send_header("Content-Length", str(len(body)))
        if location is not None:
            self.send_header("Location", location)
        self.end_headers()
        if send_body:
            self.wfile.write(body)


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
        message = f"<p>Lantern has no site yet:</p><pre>{html.escape(status.error)}</pre>"
    return f"<!DOCTYPE html>\n<title>Lantern</title>\n<h1>Lantern</h1>\n{message}\n".encode()


def make_server(builder: build_loop.Builder, host: str, port: int) -> ThreadingHTTPServer:
    """Make the HTTP server; it starts serving when ``serve_forever`` is called.

    Args:
        builder: The build loop whose site and status it serves.
        host: The address to listen on.
        port: The port; 0 picks a free one.

    Returns:
        The server, already listening.
    """
    return _Server((host, port), builder)


def serve(*, data: Path, host: str, port: int, env: Mapping[str, str]) -> None:
    """Run the service until it is stopped (SIGTERM or Ctrl-C).

    Args:
        data: The data folder (DESIGN.md §15.1).
        host: The address to listen on.
        port: The port.
        env: The environment: ``LANTERN_REPO_URL``, and ``LANTERN_TOKEN`` in place of the token file.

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
    try:
        server = make_server(builder, host, port)
    except OSError as problem:
        raise ServiceError(
            f"can't listen on {host}:{port}: {problem.strerror}: stop what uses the port or pass another --port"
        ) from problem
    stop = threading.Event()
    threading.Thread(target=build_loop.run, args=(builder, stop), name="build", daemon=True).start()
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


def _stop(signum: int, frame: FrameType | None) -> None:
    """End ``serve_forever`` on SIGTERM; as process 1 in a container, Python would otherwise ignore it."""
    raise KeyboardInterrupt
