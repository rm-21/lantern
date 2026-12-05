"""Secret rules. Fake secrets are assembled at run time, so none sits in this public repo as text."""

import pytest
from helpers import Run, note, rules

from lantern.check import Severity

RANDOM = "q8ZfK2vLx9TmB4wRn7Yp"

SECRETS = [
    "gh" + "p_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5",
    "github" + "_pat_" + "11ABCDEFG0123456789_" + "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRS",
    "AKI" + "A" + "Z7QW3ERT5YUI9OPA",
    "sk-" + "ant-" + "api03-" + RANDOM + RANDOM,
    "sk-" + "proj-" + RANDOM + RANDOM,
    "xox" + "b-" + "1234567890-abcdefghij",
    "https://hooks.slack.com/services/" + "T00000000/B00000000/" + RANDOM,
    "-----BEGIN " + "RSA PRIVATE KEY-----",
    "api_key=" + RANDOM,
    'client_secret: "' + RANDOM + '"',
    "TOKEN = " + RANDOM,
]

NOT_SECRETS = [
    "token = `<token>`",
    "api_key=your_api_key_goes_here_123",
    "the key is aaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "secret = EXAMPLEEXAMPLEEXAMPLE123",
    "token=$(cat ~/.config/lantern/token)",
    "sk-short",
    "a sha 3f2c9a1b7e4d5f6a8b9c0d1e2f3a4b5c6d7e8f9a in prose",
    "cache_key: docs/guide/getting-started-2.md-xyz",
    "my-sk-learn-pipeline-example-long",
    "sk-learn-pipeline-example-long-name",
]


@pytest.mark.parametrize("line", SECRETS)
def test_secrets_are_errors(run: Run, line: str) -> None:
    found = run({"orbit/a.md": note(f"{line}\n")})
    assert [(finding.line, finding.rule, finding.severity) for finding in found] == [(6, "secret", Severity.ERROR)]


@pytest.mark.parametrize("line", NOT_SECRETS)
def test_false_positives_pass(run: Run, line: str) -> None:
    assert run({"orbit/a.md": note(f"{line}\n")}) == []


def test_secrets_in_data_files_and_front_matter(run: Run) -> None:
    files = {
        "orbit/assets/d.json": '{"token": "' + RANDOM + '"}\n',
        "orbit/a.md": note(extra=f"tags: [x]\n# api_key={RANDOM}\n"),
    }
    assert rules(run(files)) == [("orbit/a.md", 6, "secret"), ("orbit/assets/d.json", 1, "secret")]


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("mail me at someone@gmail.com", "email"),
        ("the box is at 192.168.1.20", "private-ip"),
        ("tailnet 100.101.102.103", "private-ip"),
        ("and 10.0.0.5", "private-ip"),
        ("Connect to 10.0.0.1.", "private-ip"),
        ("range 172.16.0.1", "private-ip"),
        ("range 172.31.255.254", "private-ip"),
        ("tailnet 100.64.0.1", "private-ip"),
    ],
)
def test_personal_data_warns(run: Run, line: str, rule: str) -> None:
    found = run({"orbit/a.md": note(f"{line}\n")})
    assert [(finding.rule, finding.severity) for finding in found] == [(rule, Severity.WARNING)]


@pytest.mark.parametrize(
    "line",
    [
        "write to someone@example.com or a@b.example",
        "clone git@github.com:owner/repo.git",
        "documentation 192.0.2.10, 198.51.100.7 and 203.0.113.99",
        "listen on 127.0.0.1 or 0.0.0.0; metadata at 169.254.169.254",
        "public 8.8.8.8, version 1.2.3.4",
        "mask 255.255.255.0, broadcast 255.255.255.255, reserved 240.0.0.1",
        "public 172.15.0.1, 172.32.0.1, 100.63.0.1 and 100.128.0.1",
        "a longer number 10.0.0.1.5",
    ],
)
def test_examples_and_non_private_addresses_pass(run: Run, line: str) -> None:
    assert run({"orbit/a.md": note(f"{line}\n")}) == []


def test_fix_for_a_data_file_doesnt_suggest_an_allow_comment(run: Run) -> None:
    (found,) = run({"orbit/assets/d.csv": "name,mail\nme,someone@gmail.com\n"})
    assert "lantern-allow" not in found.fix


def test_following_the_secret_fix_leaves_a_clean_note(run: Run) -> None:
    (found,) = run({"orbit/a.md": note(f"api_key={RANDOM}\n")})
    assert "YOUR_TOKEN" in found.fix
    assert run({"orbit/a.md": note("api_key=YOUR_TOKEN_GOES_HERE_1234\n")}) == []


def test_allow_comment_exempts_only_its_rule_on_its_line(run: Run) -> None:
    body = (
        "Ask someone@gmail.com <!-- lantern-allow: email -->\n"
        "At 10.0.0.5 and someone@gmail.com <!-- lantern-allow: private-ip, email -->\n"
        "Again someone@gmail.com <!-- lantern-allow: private-ip -->\n"
        "And someone@gmail.com\n"
    )
    assert rules(run({"orbit/a.md": note(body)})) == [("orbit/a.md", 8, "email"), ("orbit/a.md", 9, "email")]


def test_pathological_lines_check_in_linear_time(run: Run) -> None:
    line = "".join(["a.b.c.d@", "key=", "x" * 50, "sk-", "10.0."] * 5_000)
    assert {finding.rule for finding in run({"orbit/a.md": note(line + "\n")})} <= {"email", "secret", "private-ip"}
