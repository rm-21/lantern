"""The web service: the site, the banner, the headers, the threads API and ``/api/status`` (DESIGN.md §8, §10.3)."""

import http.client
import json
import socket
from collections.abc import Iterator
from dataclasses import dataclass, fields
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path

import pytest
from helpers import (
    NOTE_ID,
    PDF,
    PDF_NAME,
    PNG,
    PNG_NAME,
    SERVICE_START,
    Clock,
    FakeForge,
    good_space,
    head_of,
    push_from_elsewhere,
    serve_app,
    service_builder,
    write,
)

from lantern import attachments
from lantern.forge.base import AuthFailedError, Closure, ForgeError, RateLimitedError, Thread, ThreadMeta
from lantern.service import app, build_loop, threads
from lantern.service.build_loop import Builder
from lantern.service.headers import SECURITY_HEADERS
from lantern.site.model import SiteModel
from lantern.site.zensical import SITE_DIR

PAGES = {
    "index.html": "<!DOCTYPE html><html><BODY class='home'><p>home</p></body></html>",
    "404.html": "<html><body>missing page</body></html>",
    "orbit/a/index.html": "<html><body>note a</body></html>",
    "assets/app.js": "let x = 1;",
    "assets/data.csv": "a,b\n",
    "a b/index.html": "<html><body>spaced</body></html>",
}


def fake_render(model: SiteModel, out: Path, *, island_class: str, timeout: float | None = None) -> Path:
    return write(out / SITE_DIR, PAGES)


@dataclass(frozen=True)
class Reply:
    status: int
    headers: dict[str, str]
    body: str

    def getheader(self, name: str) -> str | None:
        return self.headers.get(name)


ORIGIN = "https://lantern.example.com"
WRITE = {"X-Lantern": "1", "Origin": ORIGIN, "Content-Type": "application/json"}
"""The headers the site's own page sends with a write."""
NOTE = f"orbit/{NOTE_ID}"


class Client:
    def __init__(self, port: int, builder: Builder, clock: Clock, forge: FakeForge) -> None:
        self.port = port
        self.builder = builder
        self.clock = clock
        self.forge = forge

    def get(self, path: str, method: str = "GET") -> Reply:
        return self.request(method, path)

    def post(self, path: str, document: object = None, headers: dict[str, str] | None = None) -> Reply:
        body = json.dumps({} if document is None else document).encode()
        return self.request("POST", path, body, WRITE if headers is None else headers)

    def request(
        self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None
    ) -> Reply:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        reply = Reply(response.status, dict(response.getheaders()), response.read().decode())
        connection.close()
        return reply

    def head(self, path: str) -> tuple[int, dict[str, str], bytes]:
        """A HEAD's status, headers and whatever followed them, as sent: http.client would hide a body."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as connection:
            connection.sendall(f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode())
            answer = b""
            while chunk := connection.recv(65536):
                answer += chunk
        head, _, body = answer.partition(b"\r\n\r\n")
        status, *lines = head.decode().split("\r\n")
        headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in lines)}
        return int(status.split()[1]), headers, body

    def json(self, reply: Reply) -> dict[str, object]:
        assert reply.getheader("Content-Type") == "application/json; charset=utf-8"
        document = json.loads(reply.body)
        assert isinstance(document, dict)
        return document


def running(
    tmp_path: Path, remote: Path, *, with_threads: bool, origin: str | None = ORIGIN, threads_off: str = app.NO_FORGE
) -> Iterator[Client]:
    clock = Clock()
    builder = service_builder(tmp_path, str(remote), fake_render, clock)
    for port, forge in serve_app(builder, clock, with_threads=with_threads, origin=origin, threads_off=threads_off):
        yield Client(port, builder, clock, forge)


@pytest.fixture
def client(tmp_path: Path, remote: Path) -> Iterator[Client]:
    """The service without threads, as ``serve`` runs it for a notes repo that isn't on GitHub."""
    yield from running(tmp_path, remote, with_threads=False)


@pytest.fixture
def api(tmp_path: Path, remote: Path) -> Iterator[Client]:
    """The service with threads over a fake forge, its site built."""
    for client in running(tmp_path, remote, with_threads=True):
        built(client, remote, tmp_path)
        yield client


def built(client: Client, remote: Path, tmp_path: Path) -> Client:
    push_from_elsewhere(remote, tmp_path, good_space())
    client.builder.poll()
    return client


def test_before_the_first_build_pages_say_the_site_is_coming(client: Client) -> None:
    response = client.get("/")
    assert response.status == 503
    assert "building the site" in response.body


def test_when_the_first_build_failed_pages_say_so_in_one_line_and_the_status_says_why(
    client: Client, remote: Path, tmp_path: Path
) -> None:
    push_from_elsewhere(remote, tmp_path, {".lantern/meta.yaml": "format: 99\n"})
    client.builder.poll()
    response = client.get("/orbit/")
    assert response.status == 503
    assert "no site yet: the newest notes failed to build." in response.body
    assert '<a href="/api/status">' in response.body
    assert "upgrade lantern" not in response.body
    assert "upgrade lantern" in json.loads(client.get("/api/status").body)["error"]


def test_when_the_first_fetch_failed_pages_keep_gits_words_to_the_status(client: Client, remote: Path) -> None:
    remote.rename(remote.with_name("gone.git"))
    client.builder.poll()
    page = client.get("/").body
    assert "no site yet: the notes repo can't be fetched." in page
    assert "git" not in page
    assert "git clone failed" in json.loads(client.get("/api/status").body)["error"]


@pytest.mark.parametrize(
    ("path", "text", "kind"),
    [
        ("/", "home", "text/html; charset=utf-8"),
        ("/orbit/a/", "note a", "text/html; charset=utf-8"),
        ("/orbit/a/index.html", "note a", "text/html; charset=utf-8"),
        ("/assets/app.js", "let x", "text/javascript; charset=utf-8"),
        ("/assets/data.csv", "a,b", "text/csv; charset=utf-8"),
        ("/a%20b/", "spaced", "text/html; charset=utf-8"),
        ("/?q=1", "home", "text/html; charset=utf-8"),
    ],
)
def test_the_site_is_served(client: Client, remote: Path, tmp_path: Path, path: str, text: str, kind: str) -> None:
    response = built(client, remote, tmp_path).get(path)
    assert response.status == 200
    assert text in response.body
    assert response.getheader("Content-Type") == kind


def test_every_response_carries_the_security_headers(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    for path in ["/", "/nowhere", "/api/status", "/orbit/a"]:
        response = client.get(path)
        for name, value in SECURITY_HEADERS.items():
            assert response.getheader(name) == value, (path, name)
    response = client.get("/", method="DELETE")  # answered by http.server itself
    assert response.getheader("Content-Security-Policy") == SECURITY_HEADERS["Content-Security-Policy"]


def test_every_response_asks_the_browser_to_check_before_reusing_it(
    client: Client, remote: Path, tmp_path: Path
) -> None:
    assert client.get("/").getheader("Cache-Control") == "no-cache"  # the placeholder, before a build
    built(client, remote, tmp_path)
    for path in ["/", "/nowhere", "/api/status", "/orbit/a", "/assets/app.js"]:
        assert client.get(path).getheader("Cache-Control") == "no-cache", path
    assert client.get("/", method="DELETE").getheader("Cache-Control") == "no-cache"  # answered by http.server


def test_a_file_unchanged_since_the_browser_fetched_it_is_a_304(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    first = client.get("/assets/app.js")
    etag = first.getheader("ETag")
    assert etag is not None
    for asked in [etag, f"W/{etag}", f'"other", {etag}', "*"]:
        again = client.request("GET", "/assets/app.js", headers={"If-None-Match": asked})
        assert (again.status, again.body, again.getheader("ETag")) == (304, "", etag), asked
        assert again.getheader("Cache-Control") == "no-cache"
    assert client.request("GET", "/assets/app.js", headers={"If-None-Match": '"other"'}).status == 200
    assert client.get("/orbit/a/").getheader("ETag") not in {None, etag}


def test_a_page_whose_banner_changes_gets_a_new_tag(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    before = client.get("/").getheader("ETag")
    push_from_elsewhere(remote, tmp_path, {".lantern/meta.yaml": "format: 99\n"})
    client.builder.poll()
    after = client.request("GET", "/", headers={"If-None-Match": before or ""})
    assert after.status == 200
    assert after.getheader("ETag") != before


def test_a_folder_without_its_slash_is_redirected(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    assert client.get("/orbit/a").getheader("Location") == "/orbit/a/"
    assert client.get("/a%20b?x=1").getheader("Location") == "/a%20b/?x=1"
    response = client.get("//orbit")  # never a protocol-relative address to another host
    assert response.status == 301
    assert response.getheader("Location") == "/orbit/"


@pytest.mark.parametrize(
    "path",
    [
        "/nowhere/",
        "/../data/build.json",
        "/%2e%2e/build.json",
        "/orbit/%00",
        "/orbit/./a/",
        "/orbit/a/index.html/",  # a file is never a folder
        "/assets/app.js/",
    ],
)
def test_a_missing_or_outside_path_gets_the_not_found_page(
    client: Client, remote: Path, tmp_path: Path, path: str
) -> None:
    response = built(client, remote, tmp_path).get(path)
    assert response.status == 404
    assert "missing page" in response.body


def test_a_link_out_of_the_site_is_not_followed(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    site = client.builder.site()
    assert site is not None
    secret = write(tmp_path, {"secret.txt": "token"}) / "secret.txt"
    (site / "leak.txt").symlink_to(secret)
    assert client.get("/leak.txt").status == 404


def test_head_sends_headers_without_a_body(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    status, headers, body = client.head("/")
    assert (status, body) == (200, b"")
    assert int(headers["content-length"]) > 0


def test_while_a_build_fails_every_page_has_the_banner(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    assert "lt-banner" not in client.get("/").body
    push_from_elsewhere(remote, tmp_path, {"orbit/b.md": "---\ntitle: <no id>\n---\n"})
    client.builder.poll()
    page = client.get("/").body
    assert page.startswith('<!DOCTYPE html><html><BODY class=\'home\'><div class="lt-banner" role="alert"')
    assert "This site is behind:" in page
    assert "orbit/b.md:" in page
    assert "lt-banner" in client.get("/nowhere").body  # the not-found page too
    assert "lt-banner" not in client.get("/assets/app.js").body


def test_status_reports_the_build(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    response = client.get("/api/status")
    assert response.getheader("Content-Type") == "application/json; charset=utf-8"
    document = json.loads(response.body)
    assert document == {
        "version": version("lantern"),
        "commit": head_of(remote),
        "built_at": "2026-12-05T09:00:00+00:00",
        "last_fetch_at": "2026-12-05T09:00:00+00:00",
        "next_fetch_at": "2026-12-05T09:02:00+00:00",
        "ok": True,
        "stale": False,
        "error": None,
        "threads_ok": False,
        "token_expires_at": None,
        "token_expires_soon": False,
    }


def test_status_reports_problems_and_staleness(client: Client, tmp_path: Path, remote: Path) -> None:
    built(client, remote, tmp_path)
    remote.rename(tmp_path / "gone.git")
    client.clock.now += timedelta(minutes=16)
    client.builder.poll()
    document = json.loads(client.get("/api/status").body)
    assert document["ok"] is False
    assert document["stale"] is True
    assert document["error"].startswith("fetching the notes repo failed:")
    assert document["commit"] is not None


def test_status_works_before_any_build(client: Client) -> None:
    document = json.loads(client.get("/api/status").body)
    assert document["commit"] is None
    assert document["built_at"] is None
    assert document["ok"] is False


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/nothing"),
        ("GET", "/api/threads/1"),
        ("POST", "/api/status"),
        ("POST", "/api/threads/1"),
        ("POST", "/api/threads/0/close"),
        ("POST", "/api/threads/01/close"),
        ("POST", "/api/threads/x/close"),
        ("POST", "/api/threads/12345678901/close"),  # past any thread number
        ("POST", "/api/threads/1/open"),
        ("POST", "/api/threads/1/close/"),
        ("POST", "/orbit/a/"),
    ],
)
def test_other_api_paths_are_json_not_found(api: Client, method: str, path: str) -> None:
    response = api.request(method, path, json.dumps(NEW).encode(), WRITE)  # a body that would start a thread
    assert response.status == 404
    assert api.json(response) == {"error": f"no such API: {path}"}
    api.get("/")  # by its answer, the server is done with the request before
    assert api.forge.calls == []


def test_serve_needs_the_repo_url(tmp_path: Path) -> None:
    with pytest.raises(app.ServiceError, match="LANTERN_REPO_URL isn't set"):
        app.serve(data=tmp_path, host="127.0.0.1", port=0, env={})


def test_serve_needs_zensical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(app.ServiceError, match=r"install lantern with its serve extra"):
        app.serve(data=tmp_path, host="127.0.0.1", port=0, env={app.REPO_URL_ENV: "https://example.com/notes.git"})


def test_serve_names_a_token_file_it_cant_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unreadable = tmp_path / "token"
    unreadable.mkdir()
    monkeypatch.setattr(app.auth, "SERVICE_TOKEN_FILE", unreadable)
    with pytest.raises(app.ServiceError, match=r"token can't be read: mount it readable") as raised:
        app.serve(data=tmp_path, host="127.0.0.1", port=0, env={app.REPO_URL_ENV: "https://example.com/notes.git"})
    assert "lantern auth" not in str(raised.value)


def test_serve_names_a_port_it_cant_listen_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.logging, "basicConfig", lambda **settings: None)  # keep the test run's logging as it is
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        with pytest.raises(app.ServiceError, match=rf"can't listen on 127\.0\.0\.1:{port}: .*pass another --port"):
            app.serve(data=tmp_path, host="127.0.0.1", port=port, env={app.REPO_URL_ENV: "https://example.com/n.git"})


@pytest.mark.parametrize("site", ["https://lantern.example.com/", ""])
def test_serve_wires_threads_from_its_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str) -> None:
    made: dict[str, object] = {}
    started: list[str] = []

    class Server:
        server_address = ("127.0.0.1", 0)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            pass

    def make_server(builder: object, host: str, port: int, **wiring: object) -> Server:
        made.update(wiring)
        return Server()

    class Thread:
        def __init__(self, *, target: object, args: tuple[object, ...], name: str, daemon: bool) -> None:
            self.name, self.args = name, args

        def start(self) -> None:
            started.append(self.name)
            if self.name == "threads":
                assert self.args[1] == tmp_path / app.BACKUP_DIR

    monkeypatch.setattr(app, "make_server", make_server)
    monkeypatch.setattr(app.threading, "Thread", Thread)
    monkeypatch.setattr(app.logging, "basicConfig", lambda **settings: None)  # keep the test run's logging as it is
    env = {app.REPO_URL_ENV: "https://github.com/owner/notes.git", app.SITE_URL_ENV: site, app.auth.TOKEN_ENV: "t"}
    app.serve(data=tmp_path, host="127.0.0.1", port=0, env=env)
    if site:
        assert (made["origin"], made["threads_off"], started) == (
            "https://lantern.example.com",
            app.NO_FORGE,
            ["build", "threads"],
        )
        assert isinstance(made["api"], threads.Threads)
    else:
        assert (made["api"], made["origin"], started) == (None, None, ["build"])
        assert str(made["threads_off"]).startswith("set LANTERN_SITE_URL")


ERROR = build_loop.Status(started_at=SERVICE_START, build_error="boom")


@pytest.mark.parametrize(
    "page",
    [
        b"<html><body-x>text</body-x></html>",  # a custom element, not the body
        b"<html><bodyguard>text</bodyguard></html>",
        b"<p>a fragment with no body</p>",
    ],
)
def test_the_banner_needs_a_real_body_tag(page: bytes) -> None:
    assert app._with_banner(page, "text/html", ERROR) == page


def test_the_banner_goes_after_the_first_body_tag_only() -> None:
    page = app._with_banner(b"<html><body\nclass='a'><body></html>", "text/html", ERROR)
    assert page.startswith(b"<html><body\nclass='a'><div class=\"lt-banner\"")
    assert page.count(b"lt-banner") == 1
    assert page.endswith(b"</div><body></html>")


def test_the_banner_is_escaped_and_only_on_html() -> None:
    status = build_loop.Status(started_at=SERVICE_START, build_error="<script>x</script>")
    assert b"&lt;script&gt;" in app._with_banner(b"<body>", "text/html", status)
    assert app._with_banner(b"<body>", "text/plain", status) == b"<body>"
    assert (
        app._with_banner(b"<body>", "text/html", build_loop.Status(started_at=SERVICE_START, fetch_error="x"))
        == b"<body>"
    )


# ── the threads API ──────────────────────────────────────────────────────────

NEW = {
    "note": NOTE,
    "page": "orbit/a",
    "quote": "the passage",
    "prefix": "before ",
    "suffix": " after",
    "heading": "Heading",
    "body": "Why *this*?",
}


def started(api: Client) -> dict[str, object]:
    response = api.post("/api/threads", NEW)
    assert response.status == 200, response.body
    return api.json(response)


def test_without_a_forge_threads_are_unavailable(client: Client, remote: Path, tmp_path: Path) -> None:
    built(client, remote, tmp_path)
    for response in [client.get(f"/api/threads?note={NOTE}"), client.post("/api/threads", NEW)]:
        assert response.status == 503
        assert client.json(response) == {"error": "this service has no forge"}


def test_threads_that_are_off_say_why(tmp_path: Path, remote: Path) -> None:
    why = "set LANTERN_SITE_URL to the site's address"
    for client in running(tmp_path, remote, with_threads=False, threads_off=why):
        built(client, remote, tmp_path)
        response = client.get(f"/api/threads?note={NOTE}")
        assert (response.status, client.json(response)) == (503, {"error": why})
        assert client.json(client.get("/api/status"))["threads_ok"] is False


@pytest.mark.parametrize(
    ("address", "origin"),
    [
        ("https://lantern.example.com", "https://lantern.example.com"),
        (" https://Lantern.Example.com/\n", "https://lantern.example.com"),
        ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
        ("", None),
        ("lantern.example.com", None),
        ("ftp://lantern.example.com", None),
        ("https://lantern.example.com/notes/", None),
        ("https://lantern.example.com/?x=1", None),
        ("https://user@lantern.example.com", None),
        ("https://lantern.example.com:port", None),
        ("https://lantern.example.com:443/", "https://lantern.example.com"),
        ("http://lantern.example.com:80", "http://lantern.example.com"),
        ("https://lantern.example.com:8443", "https://lantern.example.com:8443"),
        ("http://[::1]:8080/", "http://[::1]:8080"),
        ("http://[::1", None),
        ("https://lantern example.com", None),
        ("https://lantern.example.com/#x", None),
        ("https://", None),
        ("https://:8080", None),
    ],
)
def test_the_sites_origin_is_read_from_its_address(address: str, origin: str | None) -> None:
    assert app.site_origin(address) == origin


@pytest.mark.parametrize(
    ("repo", "site", "off"),
    [
        ("/srv/git/notes.git", "https://lantern.example.com", "the notes repo (LANTERN_REPO_URL) isn't on GitHub"),
        ("https://github.com/owner/notes.git", "", "set LANTERN_SITE_URL to the site's address"),
        ("https://github.com/owner/notes.git", "lantern.example.com", "set LANTERN_SITE_URL to the site's address"),
    ],
)
def test_without_github_or_the_sites_address_threads_are_off(
    repo: str, site: str, off: str, caplog: pytest.LogCaptureFixture
) -> None:
    forge, origin, why = app._forge(repo, site, "token")
    assert (forge, origin) == (None, None)
    assert why.startswith(off)
    assert f"threads are off: {why}" in caplog.text
    assert repo not in why  # the reason goes to every visitor: no address of the deployment


def test_with_github_and_the_sites_address_threads_are_on() -> None:
    forge, origin, why = app._forge("https://github.com/owner/notes.git", "https://lantern.example.com/", "token")
    assert forge is not None
    assert forge.repo == "owner/notes"
    assert origin == "https://lantern.example.com"
    assert why == app.NO_FORGE


def test_a_new_thread_comes_back_with_its_message_as_html(api: Client, remote: Path) -> None:
    document = started(api)
    assert document == {
        "number": 1,
        "note": NOTE,
        "page": "orbit/a",
        "commit": head_of(remote),
        "heading": "Heading",
        "quote": "the passage",
        "prefix": "before ",
        "suffix": " after",
        "v": 1,
        "open": True,
        "closure": None,
        "messages": [
            {"author": "you", "html": "<p>Why <em>this</em>?</p>\n", "created_at": "2026-12-05T09:00:00+00:00"}
        ],
    }


def test_a_notes_threads_are_listed(api: Client) -> None:
    started(api)
    response = api.get(f"/api/threads?note={NOTE}")
    assert response.status == 200
    [thread] = json.loads(response.body)["threads"]
    assert thread["number"] == 1


def test_a_note_with_no_threads_lists_none(api: Client) -> None:
    assert api.json(api.get(f"/api/threads?note={NOTE}")) == {"threads": []}


@pytest.mark.parametrize("query", ["", "?note=", "?other=1", f"?note={NOTE}&note={NOTE}"])
def test_listing_needs_one_note(api: Client, query: str) -> None:
    response = api.get(f"/api/threads{query}")
    assert response.status == 400
    assert api.json(response) == {"error": "name one note: ?note=<project>/<id>"}


def test_a_note_not_on_the_site_is_not_found(api: Client) -> None:
    response = api.get("/api/threads?note=orbit/01JF3K8V2Q")
    assert response.status == 404
    assert "no note orbit/01JF3K8V2Q on the site" in json.loads(response.body)["error"]


def test_writing_in_a_thread_and_closing_it(api: Client) -> None:
    started(api)
    response = api.post("/api/threads/1/messages", {"body": "and [this](/orbit/a/)"})
    assert response.status == 200
    assert api.json(response) == {
        "author": "you",
        "html": '<p>and <a href="/orbit/a/" rel="noopener noreferrer">this</a></p>\n',
        "created_at": "2026-12-05T09:00:00+00:00",
    }
    closed = json.loads(api.post("/api/threads/1/close").body)
    assert closed["open"] is False
    assert closed["closure"] == {"how": "done", "commit": None, "note": None}
    assert len(closed["messages"]) == 2


def test_a_closure_saying_how_it_was_resolved_is_sent(api: Client) -> None:
    started(api)
    api.forge.close(1, Closure(how="resolved", note="answered in the guide"))
    [thread] = json.loads(api.get(f"/api/threads?note={NOTE}").body)["threads"]
    assert thread["closure"] == {"how": "resolved", "commit": None, "note": "answered in the guide"}


def test_a_message_from_github_is_cleaned(api: Client) -> None:
    started(api)
    api.forge.add_message(1, "<script>alert(1)</script> [x](javascript:alert(1)) \u202eevil", "claude")
    [thread] = json.loads(api.get(f"/api/threads?note={NOTE}").body)["threads"]
    assert thread["messages"][1]["author"] == "claude"  # an agent's reply keeps its name
    html = thread["messages"][1]["html"]
    assert "<script>" not in html
    assert "href" not in html  # a script link stays text
    assert "‮" not in html


@pytest.mark.parametrize("path", ["/api/threads/7/messages", "/api/threads/7/close"])
def test_a_thread_that_doesnt_exist_is_not_found(api: Client, path: str) -> None:
    response = api.post(path, {"body": "hi"})
    assert response.status == 404
    assert api.json(response) == {"error": "no Lantern thread #7"}


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({"Origin": ORIGIN, "Content-Type": "application/json"}, "a write needs the header X-Lantern: 1"),
        ({**WRITE, "X-Lantern": "true"}, "a write needs the header X-Lantern: 1"),
        ({"X-Lantern": "1", "Content-Type": "application/json"}, "writes are taken only from the site's own pages"),
        ({**WRITE, "Origin": "https://evil.example.com"}, "writes are taken only from the site's own pages"),
        ({**WRITE, "Origin": "null"}, "writes are taken only from the site's own pages"),
        ({**WRITE, "Origin": f"{ORIGIN}/"}, "writes are taken only from the site's own pages"),
    ],
)
def test_a_write_from_anywhere_but_the_site_is_refused(api: Client, headers: dict[str, str], message: str) -> None:
    response = api.post("/api/threads", NEW, headers)
    assert response.status == 403
    assert api.json(response) == {"error": message}
    assert api.forge.calls == []


def test_without_the_sites_origin_no_write_is_taken(tmp_path: Path, remote: Path) -> None:
    for client in running(tmp_path, remote, with_threads=True, origin=None):
        built(client, remote, tmp_path)
        for headers in [WRITE, {k: v for k, v in WRITE.items() if k != "Origin"}]:
            response = client.post("/api/threads", NEW, headers)
            assert response.status == 403
            assert client.json(response) == {"error": "writes are taken only from the site's own pages"}


def test_every_threads_error_has_an_answer() -> None:
    kinds = list(threads.ThreadsError.__subclasses__())
    while kinds:
        kind = kinds.pop()
        kinds += kind.__subclasses__()
        assert any(issubclass(kind, answered) for answered in app._ERROR_STATUS), kind


@pytest.mark.parametrize("kind", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data", ""])
def test_a_write_must_be_json(api: Client, kind: str) -> None:
    response = api.post("/api/threads", NEW, {**WRITE, "Content-Type": kind})
    assert response.status == 415
    assert api.json(response)["error"] == "send the request as application/json"
    assert api.forge.calls == []


def test_json_with_a_charset_is_json(api: Client) -> None:
    response = api.post("/api/threads", NEW, {**WRITE, "Content-Type": "Application/JSON ; charset=utf-8"})
    assert response.status == 200


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        (b"{not json", 400, "the request isn't JSON"),
        (b"\xff\xfe", 400, "the request isn't JSON"),  # read as a UTF-16 mark, then not JSON
        (b'{"body": "\xff"}', 400, "the request isn't JSON"),  # not UTF-8 at all
        (b"[1]", 400, "the request must be a JSON object"),
        (b"3", 400, "the request must be a JSON object"),
        (b"null", 400, "the request must be a JSON object"),
        (b'{"body": 3}', 400, "the request needs body, as text"),
        (b"{}", 400, "the request needs body, as text"),
        (b'{"body": "\\ud800"}', 400, "the request's body isn't valid text: it holds a lone surrogate"),
        (b'{"body": "' + b"x" * app.REQUEST_BYTES + b'"}', 413, "the request is over 16 KB"),
    ],
)
def test_a_write_must_be_a_small_json_object(api: Client, body: bytes, status: int, message: str) -> None:
    started(api)
    response = api.request("POST", "/api/threads/1/messages", body, WRITE)
    assert response.status == status
    assert api.json(response) == {"error": message}


@pytest.mark.parametrize("field", list(NEW))
def test_a_new_thread_needs_every_field_as_text(api: Client, field: str) -> None:
    for broken in [{k: v for k, v in NEW.items() if k != field}, {**NEW, field: None}, {**NEW, field: ["x"]}]:
        response = api.post("/api/threads", broken)
        assert response.status == 400
        assert api.json(response) == {"error": f"the request needs {field}, as text"}
    assert api.forge.calls == []


@pytest.mark.parametrize(
    ("length", "body"),
    [
        ({"Transfer-Encoding": "chunked"}, b"2\r\n{}\r\n0\r\n\r\n"),
        ({"Transfer-Encoding": "chunked", "Content-Length": "2"}, b"{}"),  # chunked wins over a length
        ({}, b""),
        ({"Content-Length": "abc"}, b"{}"),
        ({"Content-Length": "-1"}, b"{}"),
        ({"Content-Length": "\u00b2"}, b"{}"),  # a digit to str.isdigit, not to int
    ],
)
def test_a_write_needs_its_length(api: Client, length: dict[str, str], body: bytes) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    connection.putrequest("POST", "/api/threads")
    for name, value in (WRITE | length).items():
        connection.putheader(name, value)
    connection.endheaders(body)
    response = connection.getresponse()
    assert response.status == 411
    assert response.getheader("Connection") == "close"
    connection.close()


def test_a_body_that_stops_arriving_times_out(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app._Handler, "timeout", 0.2)
    headers = "".join(f"{name}: {value}\r\n" for name, value in WRITE.items())
    with socket.create_connection(("127.0.0.1", api.port), timeout=5) as connection:
        connection.sendall(f"POST /api/threads HTTP/1.1\r\nHost: x\r\n{headers}Content-Length: 50\r\n\r\n{{".encode())
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, body = answer.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 408 ")
    assert json.loads(body) == {"error": "the request's body stopped arriving: send it whole"}


def test_an_idle_connection_is_closed(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    assert app._Handler.timeout == app.READ_SECONDS  # shortened below, so the test doesn't wait it out
    monkeypatch.setattr(app._Handler, "timeout", 0.2)
    with socket.create_connection(("127.0.0.1", client.port), timeout=5) as connection:
        assert connection.recv(65536) == b""


def test_a_length_too_long_to_read_is_too_large(api: Client) -> None:
    started(api)
    response = api.request("POST", "/api/threads/1/messages", b"{}", {**WRITE, "Content-Length": "9" * 5000})
    assert response.status == 413
    assert api.json(response) == {"error": "the request is over 16 KB"}


def test_a_broken_threads_rule_is_a_bad_request(api: Client) -> None:
    response = api.post("/api/threads", {**NEW, "page": "orbit/b"})
    assert response.status == 400
    assert "isn't note orbit/01JF3K8V2M's page" in json.loads(response.body)["error"]


def test_too_many_writes_says_when_to_retry(api: Client) -> None:
    for _ in range(20):
        started(api)
    api.clock.now += timedelta(seconds=15.5)
    response = api.post("/api/threads", NEW)
    assert response.status == 429
    assert response.getheader("Retry-After") == "45"  # 44.5 s, rounded up: never too early
    assert "20 writes in a minute is the limit" in json.loads(response.body)["error"]


def test_a_retry_time_already_past_still_says_wait_a_second(api: Client) -> None:
    api.forge.fail = RateLimitedError("slow down", api.clock.now - timedelta(seconds=1))
    assert api.post("/api/threads", NEW).getheader("Retry-After") == "1"


def test_a_rate_limited_forge_says_when_to_retry(api: Client) -> None:
    api.forge.fail = RateLimitedError("slow down", api.clock.now + timedelta(minutes=5))
    response = api.post("/api/threads", NEW)
    assert response.status == 503
    assert response.getheader("Retry-After") == "300"


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        (AuthFailedError("Bad credentials"), "GitHub refused the service's token"),
        (ForgeError("down"), "can't be reached"),
    ],
)
def test_a_forge_problem_makes_threads_unavailable(api: Client, problem: ForgeError, message: str) -> None:
    api.forge.fail = problem
    response = api.get(f"/api/threads?note={NOTE}")
    assert response.status == 503
    assert response.getheader("Retry-After") is None
    assert message in json.loads(response.body)["error"]


def test_an_unexpected_error_is_a_json_500(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(project: str) -> list[object]:
        raise RuntimeError("bug")

    monkeypatch.setattr(api.forge, "threads", broken)
    response = api.get(f"/api/threads?note={NOTE}")
    assert response.status == 500
    assert api.json(response) == {"error": "the service failed: see its log"}
    for name, value in SECURITY_HEADERS.items():
        assert response.getheader(name) == value


def test_head_on_the_threads_api_sends_no_body(api: Client) -> None:
    status, headers, body = api.head(f"/api/threads?note={NOTE}")
    assert (status, body) == (200, b"")
    assert int(headers["content-length"]) > 0


def test_status_reports_the_threads_and_the_token(api: Client) -> None:
    api.forge.token_expires_at = api.clock.now + timedelta(days=60)
    assert api.json(api.get("/api/status"))["token_expires_soon"] is False
    api.clock.now += threads.CACHE_FOR  # status asks the forge again
    api.forge.token_expires_at = api.clock.now + timedelta(days=10)
    document = api.json(api.get("/api/status"))
    assert document["threads_ok"] is True
    assert document["token_expires_at"] == "2026-12-15T09:01:00+00:00"  # noqa: S105 - a date, not a password
    assert document["token_expires_soon"] is True
    api.forge.fail = ForgeError("down")
    api.get(f"/api/threads?note={NOTE}")
    assert api.json(api.get("/api/status"))["threads_ok"] is False


def test_a_thread_document_keeps_every_field_of_its_passage() -> None:
    meta = ThreadMeta(NOTE, "orbit/a", "c0ffee", "Heading", "the passage", "before ", " after")
    document = app.thread_document(Thread(7, meta, ()))
    assert len(document) == len(fields(ThreadMeta)) + 4  # no passage field shares a name with the thread's own
    assert all(document[field.name] == getattr(meta, field.name) for field in fields(ThreadMeta))


# ── files attached to threads ────────────────────────────────────────────────


def raw(
    client: Client, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
    connection.request(method, path, body, headers or {})
    response = connection.getresponse()
    answer = (response.status, dict(response.getheaders()), response.read())
    connection.close()
    return answer


def upload(client: Client, data: bytes, kind: str, headers: dict[str, str] | None = None) -> Reply:
    return client.request("POST", "/api/files", data, {**WRITE, "Content-Type": kind, **(headers or {})})


def test_a_file_sent_is_kept_and_served_back(api: Client) -> None:
    response = upload(api, PNG, "image/png")
    assert response.status == 200
    assert api.json(response) == {"name": PNG_NAME, "url": f"/api/files/{PNG_NAME}"}
    status, headers, body = raw(api, "GET", f"/api/files/{PNG_NAME}")
    assert (status, body) == (200, PNG)
    assert headers["Content-Type"] == "image/png"
    assert headers["Content-Disposition"] == f'inline; filename="{PNG_NAME}"'
    assert headers["ETag"] == f'"{PNG_NAME}"'
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_a_file_that_isnt_an_image_only_downloads_and_nothing_in_it_runs(api: Client) -> None:
    upload(api, PDF, "application/pdf")
    status, headers, _ = raw(api, "GET", f"/api/files/{PDF_NAME}")
    assert status == 200
    assert headers["Content-Disposition"] == f'attachment; filename="{PDF_NAME}"'
    connection = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    connection.request("GET", f"/api/files/{PDF_NAME}")
    policies = connection.getresponse().headers.get_all("Content-Security-Policy") or []
    connection.close()
    assert "sandbox" in policies


def test_a_file_the_browser_has_is_a_304(api: Client) -> None:
    status, headers, body = raw(api, "GET", f"/api/files/{PNG_NAME}", headers={"If-None-Match": f'"{PNG_NAME}"'})
    assert (status, body) == (304, b"")
    assert headers["ETag"] == f'"{PNG_NAME}"'
    assert api.forge.calls == []


def test_a_file_the_browser_has_another_of_is_sent_and_head_sends_no_body(api: Client) -> None:
    upload(api, PNG, "image/png")
    status, _, body = raw(api, "GET", f"/api/files/{PNG_NAME}", headers={"If-None-Match": f'"{PDF_NAME}"'})
    assert (status, body) == (200, PNG)
    status, headers, body = raw(api, "HEAD", f"/api/files/{PNG_NAME}")
    assert (status, body, headers["Content-Length"]) == (200, b"", str(len(PNG)))


@pytest.mark.parametrize("name", [PNG_NAME, "../index.html", f"{'a' * 64}.svg", ""])
def test_a_file_never_kept_is_not_found(api: Client, name: str) -> None:
    response = api.get(f"/api/files/{name}")
    assert response.status == 404
    assert "error" in api.json(response)


def test_a_file_from_anywhere_but_the_site_is_refused(api: Client) -> None:
    response = upload(api, PNG, "image/png", {"Origin": "https://evil.example.com"})
    assert response.status == 403
    assert api.forge.calls == []


@pytest.mark.parametrize("kind", ["image/svg+xml", "text/html", ""])
def test_a_file_of_a_kind_not_taken_is_refused(api: Client, kind: str) -> None:
    response = upload(api, b"<svg/>", kind)
    assert response.status == 415
    assert api.forge.calls == []


def test_a_file_not_of_the_kind_it_was_sent_as_is_refused(api: Client) -> None:
    response = upload(api, PDF, "image/png")
    assert response.status == 400
    assert str(api.json(response)["error"]).startswith("the file isn't image/png, as it was sent")


def test_a_file_over_the_limit_is_refused_unread(api: Client) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    connection.putrequest("POST", "/api/files")
    for name, value in {
        **WRITE,
        "Content-Type": "text/plain",
        "Content-Length": str(attachments.FILE_BYTES + 1),
    }.items():
        connection.putheader(name, value)
    connection.endheaders()
    response = connection.getresponse()
    assert response.status == 413
    assert json.loads(response.read())["error"] == "the file is over 5 MB: send a smaller one"
    connection.close()
