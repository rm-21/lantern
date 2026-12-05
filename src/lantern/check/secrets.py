"""Secret rules: known token formats and random values are errors; emails and private addresses warn.

Random values count after key=, secret= or token=. Documentation examples (example.com, the RFC 5737
ranges) are left alone (DESIGN.md §6).
"""

import ipaddress
import math
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import PurePosixPath

from lantern import space
from lantern.check.findings import Finding, error, warning

SECRET_RULE = "secret"  # noqa: S105 -- a rule name, not a password
EMAIL_RULE = "email"
PRIVATE_IP_RULE = "private-ip"

_KNOWN_FORMATS = (
    ("a GitHub token", re.compile(r"(?<![\w-])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})")),
    ("an AWS access key", re.compile(r"(?<![\w-])(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    # API keys hold a digit within their first characters; kebab-case words after sk- (sk-learn-...) don't.
    ("an Anthropic API key", re.compile(r"(?<![\w-])sk-ant-(?=[A-Za-z_-]{0,30}\d)[A-Za-z0-9_-]{20,}")),
    (
        "an OpenAI API key",
        re.compile(r"(?<![\w-])sk-(?!ant-)(?:proj-|svcacct-|admin-)?(?=[A-Za-z_-]{0,30}\d)[A-Za-z0-9_-]{20,}"),
    ),
    ("a Slack token", re.compile(r"(?<![\w-])xox[abposr]-[A-Za-z0-9-]{10,}")),
    ("a Slack webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
)
# Every repeat is bounded and starts after a non-name character, so a long line can't make these slow.
_ASSIGNED = re.compile(
    r"(?i)(?<![\w.-])([\w.-]{0,40}?(?:key|secret|token))[\"']?\s{0,5}[:=]\s{0,5}[\"']?([A-Za-z0-9/+_=.-]{20,200})"
)
_PLACEHOLDER = re.compile(r"(?i)example|placeholder|your[_-]|xxxx|changeme|dummy|redacted")
_SEPARATORS = re.compile(r"[/._-]")
MIN_ENTROPY = 3.5
"""Bits per character from which a value after key=/secret=/token= is taken for a real secret."""

_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@((?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24})\b")
_EXAMPLE_DOMAINS = re.compile(r"(?i)(?:^|\.)(?:example\.(?:com|org|net)|example|test|invalid|localhost)$")
# A full stop after the address may end its sentence; one followed by a digit makes it a longer number.
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")
# Addresses that point into someone's own network: RFC 1918 and the shared (CGNAT, tailnet) range.
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)


def _entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(count / len(value) * math.log2(count / len(value)) for count in counts.values())


def _looks_random(value: str) -> bool:
    words = _SEPARATORS.split(value)
    if len(words) >= 3 and all(word.isalpha() or word.isdigit() for word in words if word):
        return False  # a path or a slug, such as docs/getting-started-2.md
    return (
        _entropy(value) >= MIN_ENTROPY
        and any(char.isdigit() for char in value)
        and any(char.isalpha() for char in value)
        and not _PLACEHOLDER.search(value)
    )


def _is_private(text: str) -> bool:
    try:
        address = ipaddress.IPv4Address(text)
    except ipaddress.AddressValueError:
        return False
    return any(address in net for net in _PRIVATE_NETWORKS)


def _keep_it(rule: str, *, allow: bool) -> str:
    """How to keep a value that must be real: an allow comment in a note; a data file can't hold one."""
    if allow:
        return f" unless it must be real; if so, end the line with <!-- lantern-allow: {rule} -->"
    return "; a warning doesn't stop a publish, so a real one can stay"


def check_text(path: PurePosixPath, text: str) -> Iterator[Finding]:
    """Scan a text file for secrets and personal data, line by line.

    Args:
        path: The file's path in the space.
        text: Its contents.

    Yields:
        A finding per match.
    """
    allow = space.is_note(path)
    for number, line in enumerate(space.lines(text), start=1):
        found_secret = False
        for name, pattern in _KNOWN_FORMATS:
            if pattern.search(line):
                found_secret = True
                yield error(
                    path,
                    number,
                    SECRET_RULE,
                    f"this line holds what looks like {name}",
                    "remove it, and revoke it if it was real; write a placeholder such as YOUR_TOKEN",
                )
        if not found_secret:
            for match in _ASSIGNED.finditer(line):
                if _looks_random(match.group(2)):
                    yield error(
                        path,
                        number,
                        SECRET_RULE,
                        f"'{match.group(1)}' is set to what looks like a real secret",
                        "replace the value with a placeholder such as YOUR_TOKEN, and revoke it if it was real",
                    )
                    break
        for match in _EMAIL.finditer(line):
            if not _EXAMPLE_DOMAINS.search(match.group(1)) and not match.group(0).lower().startswith("git@"):
                yield warning(
                    path,
                    number,
                    EMAIL_RULE,
                    f"email address {match.group(0)}",
                    "use one at example.com" + _keep_it(EMAIL_RULE, allow=allow),
                )
        for match in _IPV4.finditer(line):
            if _is_private(match.group(0)):
                yield warning(
                    path,
                    number,
                    PRIVATE_IP_RULE,
                    f"private address {match.group(0)}",
                    "use a documentation address (192.0.2.x, 198.51.100.x, 203.0.113.x)"
                    + _keep_it(PRIVATE_IP_RULE, allow=allow),
                )
