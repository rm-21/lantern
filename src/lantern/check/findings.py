"""What the checker reports: one finding per problem, naming file, line, rule and fix."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from lantern.space import ASSETS_DIR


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

    def headline(self, file: str) -> str:
        """The finding in one line, ``<file>:<line>: <severity> [<rule>] <message>``, without its fix.

        Args:
            file: How to name the file to the reader.
        """
        where = file + (f":{self.line}" if self.line is not None else "")
        return f"{where}: {self.severity} [{self.rule}] {self.message}"


def errors(findings: Iterable[Finding]) -> list[Finding]:
    """The errors among findings, in their order."""
    return [finding for finding in findings if finding.severity is Severity.ERROR]


def error_count(findings: Iterable[Finding]) -> int:
    """Count the errors among findings: any error fails a check."""
    return len(errors(findings))


def error(path: PurePosixPath, line: int | None, rule: str, message: str, fix: str) -> Finding:
    """Make an error finding."""
    return Finding(path, line, rule, Severity.ERROR, message, fix)


def warning(path: PurePosixPath, line: int | None, rule: str, message: str, fix: str) -> Finding:
    """Make a warning finding."""
    return Finding(path, line, rule, Severity.WARNING, message, fix)


ISLANDS_GUIDE = "see `lantern guide islands`"
"""The fix text's pointer to the islands guide."""
NOT_INCLUDED = "if the file is there, lantern.yaml's include must cover it"
"""The fix text's second half when a linked file is missing: only what ``include`` matches is published."""
ASSET_NOT_INCLUDED = f"{NOT_INCLUDED} ('{ASSETS_DIR}/**' for the {ASSETS_DIR} folder)"
"""The same, when a linked asset (an image, a chart's data) is missing."""
