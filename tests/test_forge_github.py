"""Tests for threads on GitHub (lantern.forge.github), against a fake of its REST API (DESIGN.md §8.3)."""

import http.client
import io
import json
import socket
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from email.message import Message as Headers

import pytest
from github_fake import CREATED, REPO, TOKEN, FakeGitHub, Refusal, running
from helpers import PNG, PNG_NAME

from lantern.forge import github
from lantern.forge.base import (
    READER,
    AuthFailedError,
    Closure,
    ForgeError,
    NotFoundError,
    RateLimitedError,
    ThreadMeta,
)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
META = ThreadMeta(
    note="orbit/01JF3K8V2M",
    page="orbit/fetching/rate-limits",
    commit="a" * 40,
    heading="Waiting",
    quote="the fetcher waits 200 ms between calls",
    prefix="Between pages, ",
    suffix=".",
)


@pytest.fixture
def fake() -> Iterator[FakeGitHub]:
    with running() as server:
        yield server


@pytest.fixture
def forge(fake: FakeGitHub) -> github.GitHub:
    return github.GitHub(REPO, TOKEN, api=fake.base, clock=lambda: NOW)


def lantern_issue(
    fake: FakeGitHub, meta: ThreadMeta = META, *, state: str = "open", extra: dict[str, object] | None = None
) -> int:
    """An issue holding a thread, as the forge writes one."""
    labels = [github.LABEL, github.project_label(meta.project)]
    return fake.add_issue(github._issue_body(meta, "Why 200 ms?"), labels=labels, state=state, extra=extra)


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("https://github.com/owner/lantern-notes.git", "owner/lantern-notes"),
        ("https://github.com/owner/lantern-notes", "owner/lantern-notes"),
        ("https://github.com/owner/lantern.notes/", "owner/lantern.notes"),
        (" https://github.com/owner/notes.git\n", "owner/notes"),
        ("/srv/git/lantern-notes.git", None),
        ("https://example.com/owner/lantern-notes.git", None),
        ("git@github.com:owner/lantern-notes.git", None),
        ("https://github.com/owner", None),
        ("https://github.com/owner/notes/tree/main", None),
    ],
)
def test_the_repo_is_read_from_a_github_url_only(url: str, repo: str | None) -> None:
    assert github.repo_of(url) == repo


def test_a_new_thread_is_an_issue_labelled_after_its_labels_are_made(fake: FakeGitHub, forge: github.GitHub) -> None:
    thread = forge.create(META, "Why 200 ms?")
    made = [(r.method, r.path.rsplit("/", 1)[-1]) for r in fake.requests if r.path.endswith(("labels", "issues"))]
    assert made == [("POST", "labels"), ("POST", "labels"), ("POST", "issues")]
    issue = fake.issues[thread.number]
    assert issue["title"] == 'orbit/fetching/rate-limits: "the fetcher waits 200 ms between calls"'
    assert [label["name"] for label in issue["labels"]] == ["lantern", "project:orbit"]  # ty: ignore[not-iterable] - the fake's shape
    assert thread.meta == META
    assert [(m.author, m.body) for m in thread.messages] == [(READER, "Why 200 ms?")]
    assert thread.open


def test_a_labels_existence_is_asked_once(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.labels.add("lantern")
    forge.create(META, "one")
    forge.create(META, "two")
    asked = [r.path for r in fake.requests if "/labels" in r.path]
    assert asked == [f"/repos/{REPO}/labels/lantern", f"/repos/{REPO}/labels/project:orbit", f"/repos/{REPO}/labels"]


def test_a_label_made_meanwhile_by_another_call_is_fine(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(r"POST .*/labels", Refusal(422, message="Validation Failed", errors=[{"code": "already_exists"}]))
    forge.setup()
    forge.setup()
    assert [r.method for r in fake.requests] == ["GET", "POST"]


def test_a_project_name_too_long_for_a_label_is_named(fake: FakeGitHub, forge: github.GitHub) -> None:
    longest = "p" * (github.LABEL_MAX - len(github.PROJECT_LABEL))
    forge.create(replace(META, note=f"{longest}/01JF3K8V2M", page=f"{longest}/a"), "fits")
    with pytest.raises(ForgeError, match="threads need a project name of at most 42 characters"):
        forge.create(replace(META, note=f"{longest}x/01JF3K8V2M", page=f"{longest}x/a"), "too long")
    assert f"project:{longest}x" not in fake.labels


def test_an_issue_github_answers_without_its_block_is_a_forge_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(r"POST .*/issues", Refusal(201, body={"number": 1, "body": "cut", "created_at": CREATED}))
    with pytest.raises(ForgeError, match="GitHub didn't keep the thread's passage"):
        forge.create(META, "Why 200 ms?")


def test_a_label_github_wont_make_is_a_forge_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(r"POST .*/labels", Refusal(422, message="Validation Failed", errors=[{"code": "invalid"}]))
    with pytest.raises(ForgeError, match="GitHub refused to make the label 'lantern': Validation Failed"):
        forge.setup()
    fake.refusals.clear()
    forge.setup()  # not remembered as made: asked again
    assert "lantern" in fake.labels


def test_a_long_passage_is_cut_in_the_title_only(forge: github.GitHub, fake: FakeGitHub) -> None:
    long = "word " * 30
    thread = forge.create(replace(META, quote=long.strip()), "?")
    title = str(fake.issues[thread.number]["title"])
    assert title.endswith('…"')
    assert len(title.split(": ", 1)[1]) <= github.TITLE_QUOTE_CHARS + 3
    assert forge.thread(thread.number).meta.quote == long.strip()


@pytest.mark.parametrize("text", ["a --> b", "<!-- lantern v=1 {} -->", '"quoted" & <b>bold</b>', "line\nbreak"])
def test_any_passage_survives_the_hidden_block(forge: github.GitHub, text: str) -> None:
    meta = replace(META, quote=text, prefix=text, heading=text)
    number = forge.create(meta, f"question about {text}").number
    thread = forge.thread(number)
    assert thread.meta == meta
    assert thread.messages[0].body == f"question about {text}"


def test_a_project_lists_its_own_threads_and_none_lists_every_lantern_thread(
    fake: FakeGitHub, forge: github.GitHub
) -> None:
    orbit = lantern_issue(fake)
    other = lantern_issue(fake, replace(META, note="atlas/01JF3K8V2M", page="atlas/a"))
    fake.add_issue("not a thread", labels=["lantern", "project:orbit"])
    fake.add_issue("a bug report", labels=["bug"])
    assert [thread.number for thread in forge.threads("orbit")] == [orbit]
    assert [thread.number for thread in forge.threads(None)] == [orbit, other]
    listed = [r.query["labels"] for r in fake.requests if r.path.endswith("/issues")]
    assert listed == [["project:orbit"], ["lantern"]]
    assert all(r.query["state"] == ["all"] for r in fake.requests if r.path.endswith("/issues"))


@pytest.mark.parametrize(
    "body",
    [
        "no block",
        "q\n\n<!-- lantern v=1 {not json} -->",
        'q\n\n<!-- lantern v=1 {"note":"orbit/01JF3K8V2M"} -->',  # fields missing
        "q\n\n<!-- lantern v=1 [] -->",
        'q\n\n<!-- lantern v=1 {"note":1,"page":"","commit":"","heading":"","quote":"","prefix":"","suffix":""} -->',
        github._issue_body(META, "q") + "\nwritten after the block",
    ],
    ids=["none", "not json", "fields missing", "not an object", "not text", "not at the end"],
)
def test_an_issue_without_a_valid_block_isnt_a_thread(fake: FakeGitHub, forge: github.GitHub, body: str) -> None:
    number = fake.add_issue(body, labels=["lantern", "project:orbit"])
    assert forge.threads("orbit") == []
    with pytest.raises(NotFoundError, match=f"no Lantern thread #{number}"):
        forge.thread(number)


def test_a_pull_request_isnt_a_thread(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake, extra={"pull_request": {"url": "x"}})
    assert forge.threads("orbit") == []
    with pytest.raises(NotFoundError):
        forge.thread(number)


def test_an_issue_whose_number_isnt_an_integer_is_a_forge_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    lantern_issue(fake, extra={"number": "1"})
    with pytest.raises(ForgeError, match="GitHub gave an issue's number as '1'"):
        forge.threads("orbit")


@pytest.mark.parametrize(
    ("answer", "said"),
    [({"items": []}, "something other than a list"), (["an issue"], "something other than an object")],
)
def test_a_list_github_garbles_is_a_forge_error(
    fake: FakeGitHub, forge: github.GitHub, answer: object, said: str
) -> None:
    fake.refuse(r"GET .*/issues", Refusal(200, body=answer))
    with pytest.raises(ForgeError, match=said):
        forge.threads("orbit")


def test_an_issue_whose_time_isnt_one_is_a_forge_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    lantern_issue(fake, extra={"created_at": "yesterday"})
    with pytest.raises(ForgeError, match="GitHub gave created_at as 'yesterday', which isn't a time"):
        forge.threads("orbit")


@pytest.mark.parametrize("status", [404, 410])
def test_a_thread_github_says_is_gone_is_not_found(fake: FakeGitHub, forge: github.GitHub, status: int) -> None:
    number = lantern_issue(fake)
    fake.refuse(r"GET .*/issues/\d+", Refusal(status))
    with pytest.raises(NotFoundError, match=f"#{number}"):
        forge.thread(number)
    fake.refuse(r"POST .*/comments", Refusal(status))
    with pytest.raises(NotFoundError, match=f"#{number}"):
        forge.add_message(number, "hi", "claude")


@pytest.mark.parametrize("status", [404, 410])
def test_a_thread_gone_before_it_is_closed_or_opened_is_not_found(
    fake: FakeGitHub, forge: github.GitHub, status: int
) -> None:
    number = lantern_issue(fake)
    fake.refuse(r"PATCH .*", Refusal(status, times=2))
    with pytest.raises(NotFoundError, match=f"#{number}"):
        forge.close(number, Closure(how="done"))
    with pytest.raises(NotFoundError, match=f"#{number}"):
        forge.reopen(number)


def test_a_newer_block_is_read_by_its_known_fields(fake: FakeGitHub, forge: github.GitHub) -> None:
    record = {**{k: v for k, v in asdict(META).items() if k != "v"}, "added_later": "x"}
    number = fake.add_issue(f"q\n\n<!-- lantern v=2 {json.dumps(record)} -->", labels=["lantern", "project:orbit"])
    assert forge.thread(number).meta == replace(META, v=2)


def test_a_block_after_windows_line_ends_is_read(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = fake.add_issue(github._issue_body(META, "q").replace("\n", "\r\n"), labels=["lantern", "project:orbit"])
    assert forge.thread(number).messages[0].body == "q"


def test_messages_carry_their_authors(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake)
    fake.add_comment(number, "written on GitHub")
    fake.add_comment(number, "<!-- lantern author=claude -->\nBecause of the limit.")
    fake.add_comment(number, "<!-- lantern author=you -->\nThanks")
    fake.add_comment(number, "<!-- lantern author=<script> -->\nodd")
    fake.add_comment(number, "<!-- lantern author=" + "x" * 41 + " -->\ntoo long")
    messages = forge.thread(number).messages
    assert [(m.author, m.body) for m in messages] == [
        (READER, "Why 200 ms?"),
        (READER, "written on GitHub"),
        ("claude", "Because of the limit."),
        (READER, "Thanks"),
        (READER, "<!-- lantern author=<script> -->\nodd"),
        (READER, "too long"),
    ]
    assert messages[1].created_at == datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def test_a_message_is_written_with_its_author_mark(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake)
    message = forge.add_message(number, "Because of the limit.", "claude")
    assert fake.comments[number][-1]["body"] == "<!-- lantern author=claude -->\nBecause of the limit."
    assert (message.author, message.body) == ("claude", "Because of the limit.")
    assert message.created_at == datetime(2026, 12, 4, 9, 30, tzinfo=UTC)
    assert forge.thread(number).messages[-1] == message


@pytest.mark.parametrize("author", ["", "two words", "-dash", "a" * 41, "x>y"])
def test_a_message_cant_be_written_as_an_author_the_mark_cant_hold(
    fake: FakeGitHub, forge: github.GitHub, author: str
) -> None:
    number = lantern_issue(fake)
    with pytest.raises(ValueError, match="can't be a message's author"):
        forge.add_message(number, "hi", author)
    assert fake.comments[number] == []


def test_writing_in_a_thread_that_isnt_there_is_not_found(forge: github.GitHub) -> None:
    with pytest.raises(NotFoundError, match="#9"):
        forge.add_message(9, "hi", "claude")


@pytest.mark.parametrize(
    ("closure", "comment"),
    [
        (Closure(how="done"), "<!-- lantern close=done -->\nClosed: done."),
        (
            Closure(how="resolved", commit="abc1234"),
            "<!-- lantern close=resolved commit=abc1234 -->\nResolved: updated in abc1234.",
        ),
        (
            Closure(how="resolved", note="answered in the thread"),
            "<!-- lantern close=resolved note -->\nanswered in the thread",
        ),
    ],
)
def test_closing_says_how_and_reads_back(
    fake: FakeGitHub, forge: github.GitHub, closure: Closure, comment: str
) -> None:
    number = lantern_issue(fake)
    thread = forge.close(number, closure)
    assert fake.comments[number][-1]["body"] == comment
    assert fake.issues[number]["state"] == "closed"
    assert thread.closure == closure
    assert [m.body for m in thread.messages] == ["Why 200 ms?"]  # the closing comment isn't a message


def test_a_closure_naming_a_bad_commit_id_is_refused(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake)
    with pytest.raises(ValueError, match="isn't a commit id"):
        forge.close(number, Closure(how="resolved", commit="main; rm"))
    assert fake.comments[number] == []


def test_a_thread_closed_on_github_without_a_mark_is_done(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake, state="closed")
    assert forge.thread(number).closure == Closure(how="done")


def test_a_mark_followed_by_a_message_no_longer_says_how_it_closed(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake)
    forge.close(number, Closure(how="resolved", commit="abc1234"))
    forge.reopen(number)
    assert forge.thread(number).open
    forge.add_message(number, "still unclear", READER)
    fake.issues[number]["state"] = "closed"  # then closed on GitHub, without a mark
    assert forge.thread(number).closure == Closure(how="done")


def test_a_mark_with_an_unknown_closure_is_a_message(fake: FakeGitHub, forge: github.GitHub) -> None:
    number = lantern_issue(fake, state="closed")
    fake.add_comment(number, "<!-- lantern close=resolved commit=nothex -->\nodd")
    thread = forge.thread(number)
    assert thread.closure == Closure(how="done")
    assert thread.messages[-1].body == "odd"


def test_long_lists_are_read_page_by_page(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.page_size = 2
    numbers = [lantern_issue(fake) for _ in range(5)]
    for index in range(3):
        fake.add_comment(numbers[0], f"message {index}")
    threads = forge.threads("orbit")
    assert [thread.number for thread in threads] == numbers
    assert [m.body for m in threads[0].messages] == ["Why 200 ms?", "message 0", "message 1", "message 2"]
    comment_calls = [r for r in fake.requests if r.path.endswith("/comments")]
    assert len(comment_calls) == 2  # two pages, for the one issue with comments


def test_a_next_page_on_another_site_isnt_followed(fake: FakeGitHub, forge: github.GitHub) -> None:
    lantern_issue(fake)
    fake.headers["Link"] = '<https://example.com/steal?page=2>; rel="next"'
    assert len(forge.threads("orbit")) == 1
    assert all(r.authorization == f"Bearer {TOKEN}" for r in fake.requests)
    assert len([r for r in fake.requests if r.path.endswith("/issues")]) == 1


def test_without_a_token_no_authorization_is_sent(fake: FakeGitHub) -> None:
    github.GitHub(REPO, None, api=fake.base).threads("orbit")
    assert [r.authorization for r in fake.requests] == [None]


@pytest.mark.parametrize(
    ("refusal", "kind", "said"),
    [
        (Refusal(401, message="Bad credentials"), AuthFailedError, "refused the token .*Bad credentials"),
        (Refusal(403, message="Resource not accessible"), AuthFailedError, "Issues read and write"),
        (Refusal(404, message="Not Found"), AuthFailedError, f"can't use the issues of {REPO}"),
        (Refusal(500, message="boom"), ForgeError, "answered 500: boom"),
        (Refusal(502), ForgeError, "answered 502"),
    ],
)
def test_refusals_become_typed_errors(
    fake: FakeGitHub, forge: github.GitHub, refusal: Refusal, kind: type[ForgeError], said: str
) -> None:
    fake.refuse(r"GET .*/issues", refusal)
    with pytest.raises(ForgeError, match=said) as raised:
        forge.threads("orbit")
    assert type(raised.value) is kind


@pytest.mark.parametrize("status", [403, 429])
def test_the_primary_rate_limit_says_when_it_ends(fake: FakeGitHub, forge: github.GitHub, status: int) -> None:
    reset = datetime(2026, 12, 5, 12, 30, tzinfo=UTC)
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(reset.timestamp()))}
    fake.refuse(r"GET .*/issues", Refusal(status, headers, "API rate limit exceeded"))
    with pytest.raises(RateLimitedError, match="rate limit is reached") as raised:
        forge.threads("orbit")
    assert raised.value.retry_at == reset


def test_a_reset_time_that_isnt_one_waits_a_minute(fake: FakeGitHub, forge: github.GitHub) -> None:
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9" * 20}
    fake.refuse(r"GET .*/issues", Refusal(403, headers, "API rate limit exceeded"))
    with pytest.raises(RateLimitedError) as raised:
        forge.threads("orbit")
    assert raised.value.retry_at == NOW + timedelta(minutes=1)


@pytest.mark.parametrize(("wait", "seconds"), [("90", 90), ("soon", 60), ("\u00b2", 60)])
def test_a_secondary_limit_waits_as_long_as_github_asks(
    fake: FakeGitHub, forge: github.GitHub, wait: str, seconds: int
) -> None:
    fake.refuse(r"POST .*/labels", Refusal(403, {"retry-after": wait}, "secondary rate limit"))
    with pytest.raises(RateLimitedError, match="slow down") as raised:
        forge.setup()
    assert (raised.value.retry_at - NOW).total_seconds() == seconds


def test_a_403_with_requests_left_isnt_a_rate_limit(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(r"GET .*/issues", Refusal(403, {"x-ratelimit-remaining": "12", "x-ratelimit-reset": "1"}))
    with pytest.raises(AuthFailedError):
        forge.threads("orbit")


def test_github_out_of_reach_is_a_forge_error() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # nothing listens once it closes
    gone = github.GitHub(REPO, TOKEN, api=f"http://127.0.0.1:{port}")
    with pytest.raises(ForgeError, match="GitHub can't be reached") as raised:
        gone.health()
    assert type(raised.value) is ForgeError
    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize(
    ("header", "expires"),
    [
        (None, None),
        ("2027-01-31 12:00:00 UTC", datetime(2027, 1, 31, 12, 0, tzinfo=UTC)),
        ("2027-01-31 12:00:00 +0530", datetime(2027, 1, 31, 6, 30, tzinfo=UTC)),
    ],
)
def test_health_reports_when_the_token_expires(
    fake: FakeGitHub, forge: github.GitHub, header: str | None, expires: datetime | None
) -> None:
    if header is not None:
        fake.headers[github.EXPIRY_HEADER] = header
    assert forge.health().token_expires_at == expires
    assert [r.path for r in fake.requests] == [f"/repos/{REPO}"]


def test_an_expiry_that_cant_be_read_is_an_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.headers[github.EXPIRY_HEADER] = "next month"
    with pytest.raises(ForgeError, match="'next month'"):
        forge.health()


def test_an_answer_cut_off_is_a_forge_error(forge: github.GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    def cut_off(*_: object, **__: object) -> None:
        raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr(urllib.request, "urlopen", cut_off)
    with pytest.raises(ForgeError, match="GitHub can't be reached"):
        forge.health()


def test_an_error_answer_cut_off_is_a_forge_error(forge: github.GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    class CutOff(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise http.client.IncompleteRead(b"{")

    def refused(*_: object, **__: object) -> None:
        raise urllib.error.HTTPError(github.API, 502, "Bad Gateway", Headers(), CutOff())

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with pytest.raises(ForgeError, match="GitHub can't be reached"):
        forge.health()


# ── files attached to threads ────────────────────────────────────────────────


def test_the_first_file_makes_its_branch_holding_only_a_readme(fake: FakeGitHub, forge: github.GitHub) -> None:
    forge.add_file(PNG_NAME, PNG)
    forge.add_file(PNG_NAME.replace("png", "txt"), b"log")  # the branch is looked up once
    assert fake.branches == {
        github.FILES_BRANCH: {
            "README.md": github.FILES_README.encode(),
            PNG_NAME: PNG,
            PNG_NAME.replace("png", "txt"): b"log",
        }
    }
    asked = [f"{request.method} {request.path}" for request in fake.requests]
    assert asked.count(f"GET /repos/{REPO}/git/ref/heads/{github.FILES_BRANCH}") == 1
    puts = [request for request in fake.requests if request.method == "PUT"]
    assert [request.body["branch"] for request in puts] == [github.FILES_BRANCH] * 2  # ty: ignore[not-subscriptable] - JSON sent


def test_a_branch_made_meanwhile_is_used(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(rf"GET /repos/{REPO}/git/ref/heads/.*", Refusal(404, message="Not Found"))
    fake.branches[github.FILES_BRANCH] = {}
    forge.add_file(PNG_NAME, PNG)
    assert fake.branches[github.FILES_BRANCH] == {PNG_NAME: PNG}


def test_a_branch_github_wont_make_is_an_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(rf"POST /repos/{REPO}/git/refs", Refusal(422, message="Reference update failed"))
    with pytest.raises(ForgeError, match=f"GitHub refused to make the branch {github.FILES_BRANCH}"):
        forge.add_file(PNG_NAME, PNG)
    assert github.FILES_BRANCH not in fake.branches


def test_a_file_kept_already_is_left_as_it_is(fake: FakeGitHub, forge: github.GitHub) -> None:
    forge.add_file(PNG_NAME, PNG)
    forge.add_file(PNG_NAME, PNG)
    assert fake.branches[github.FILES_BRANCH][PNG_NAME] == PNG
    sent = [r.method for r in fake.requests if r.path.endswith(f"/contents/{PNG_NAME}")]
    assert sent == ["PUT", "PUT", "GET"]  # sent without its sha, the second is refused (422), and it is there


def test_a_file_github_wont_keep_is_an_error(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(rf"PUT /repos/{REPO}/contents/.*", Refusal(409, message="is at a different commit"))
    with pytest.raises(
        ForgeError, match=f"GitHub didn't keep the file {PNG_NAME}: is at a different commit: try again"
    ):
        forge.add_file(PNG_NAME, PNG)


def test_a_file_is_read_whole_as_raw_bytes(fake: FakeGitHub, forge: github.GitHub) -> None:
    forge.add_file(PNG_NAME, PNG)
    assert forge.file(PNG_NAME) == PNG
    assert fake.media[-1] == github.RAW_MEDIA
    assert fake.requests[-1].query == {"ref": [github.FILES_BRANCH]}


def test_a_missing_file_is_not_found(fake: FakeGitHub, forge: github.GitHub) -> None:
    with pytest.raises(NotFoundError, match=f"no file {PNG_NAME} attached to a thread in {REPO}"):
        forge.file(PNG_NAME)


def test_a_token_that_cant_write_files_is_told_the_permission(fake: FakeGitHub, forge: github.GitHub) -> None:
    fake.refuse(r"POST .*/git/trees", Refusal(403, message="Resource not accessible by personal access token"))
    with pytest.raises(AuthFailedError, match=r"can't use the attached files of .*: give it Contents read and write"):
        forge.add_file(PNG_NAME, PNG)


@pytest.mark.parametrize("name", ["../README.md", f"{'a' * 64}.svg", "x?ref=main"])
def test_only_a_files_name_reaches_githubs_paths(fake: FakeGitHub, forge: github.GitHub, name: str) -> None:
    with pytest.raises(ValueError, match="isn't an attached file's name"):
        forge.file(name)
    with pytest.raises(ValueError, match="isn't an attached file's name"):
        forge.add_file(name, PNG)
    assert fake.requests == []
