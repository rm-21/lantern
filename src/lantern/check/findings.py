"""What the checker reports: one finding per problem, naming file, line, rule and fix."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath


class Severity(StrEnum):
    """How bad a finding is: errors fail the check, warnings don't."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class Finding:
    """One problem found in the tree.

    Attributes:
        path: The file, relative to the top of the notes repo.
        line: The 1-based line, or None for a problem with the whole file.
        rule: The rule's name, as written in a ``<!-- lantern-allow: <rule> -->`` comment.
        severity: Error or warning.
        message: What is wrong.
        fix: What to do about it.
    """

    path: PurePosixPath
    line: int | None
    rule: str
    severity: Severity
    message: str
    fix: str


def error_count(findings: Iterable[Finding]) -> int:
    """Count the errors among findings: any error fails a check."""
    return sum(finding.severity is Severity.ERROR for finding in findings)


def error(path: PurePosixPath, line: int | None, rule: str, message: str, fix: str) -> Finding:
    """Make an error finding."""
    return Finding(path, line, rule, Severity.ERROR, message, fix)


def warning(path: PurePosixPath, line: int | None, rule: str, message: str, fix: str) -> Finding:
    """Make a warning finding."""
    return Finding(path, line, rule, Severity.WARNING, message, fix)


ISLANDS_GUIDE = "see `lantern guide islands`"
"""The fix text's pointer to the islands guide."""
