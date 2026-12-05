"""The web service: serving the built site, the banner, the headers and ``/api/status`` (DESIGN.md §8, §10.3)."""

import http.client
import json
import socket
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import SERVICE_START, Clock, good_space, head_of, push_from_elsewhere, service_builder, write

from lantern.service import app, build_loop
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


class Client:
    def __init__(self, port: int, builder: Builder, clock: Clock) -> None:
        self.port = port
        self.builder = builder
        self.clock = clock

    def get(self, path: str, method: str = "GET") -> Reply:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path)
        response = connection.getresponse()
        reply = Reply(response.status, dict(response.getheaders()), response.read().decode())
        connection.close()
        return reply


@pytest.fixture
def client(tmp_path: Path, remote: Path) -> Iterator[Client]:
    clock = Clock()
    builder = service_builder(tmp_path, str(remote), fake_render, clock)
    server = app.make_server(builder, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield Client(server.server_address[1], builder, clock)
    server.shutdown()
    server.server_close()


def built(client: Client, remote: Path, tmp_path: Path) -> Client:
    push_from_elsewhere(remote, tmp_path, good_space())
    client.builder.poll()
    return client


def test_before_the_first_build_pages_say_the_site_is_coming(client: Client) -> None:
    response = client.get("/")
    assert response.status == 503
    assert "building the site" in response.body


def test_when_the_first_build_failed_pages_say_why(client: Client, remote: Path, tmp_path: Path) -> None:
    push_from_elsewhere(remote, tmp_path, {".lantern/meta.yaml": "format: 99\n"})
    client.builder.poll()
    response = client.get("/orbit/")
    assert response.status == 503
    assert "upgrade lantern" in response.body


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
    response = client.get("/", method="HEAD")
    assert response.status == 200
    assert int(response.getheader("Content-Length") or 0) > 0
    assert response.body == ""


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
        "version": document["version"],
        "commit": head_of(remote),
        "built_at": "2026-12-05T09:00:00+00:00",
        "last_fetch_at": "2026-12-05T09:00:00+00:00",
        "ok": True,
        "stale": False,
        "error": None,
    }
    assert document["version"]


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


def test_other_api_paths_are_json_not_found(client: Client) -> None:
    response = client.get("/api/threads")
    assert response.status == 404
    assert json.loads(response.body) == {"error": "no such API: /api/threads"}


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
