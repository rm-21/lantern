"""Body rules: no level-1 heading, known callouts, and closed code fences that name their language."""

from collections.abc import Iterator

from lantern.check.context import Note
from lantern.check.findings import Finding, error

TITLE_RULE = "title-heading"
CALLOUT_RULE = "callout"
FENCE_RULE = "code-fence"
CALLOUT_KINDS = ("note", "tip", "warning")


def check_note(note: Note) -> Iterator[Finding]:
    """Check one note's body.

    Args:
        note: The note.

    Yields:
        A finding per problem.
    """
    document = note.document
    for heading in document.headings:
        if heading.level == 1:
            yield error(
                note.path,
                heading.line,
                TITLE_RULE,
                f"the body has a level-1 heading '{heading.text}'; the title comes from front matter",
                "remove it (the page shows the front matter title), or make it '##'",
            )
    for callout in document.callouts:
        if callout.kind.lower() not in CALLOUT_KINDS:
            yield error(
                note.path,
                callout.line,
                CALLOUT_RULE,
                f"unknown callout '[!{callout.kind}]'",
                f"use one of {', '.join(f'[!{kind}]' for kind in CALLOUT_KINDS)}",
            )
    for fence in document.fences:
        if not fence.closed:
            yield error(
                note.path,
                fence.line,
                FENCE_RULE,
                "this code block is never closed",
                "end it with a line holding the same fence (``` or ~~~)",
            )
        elif not fence.lang:
            yield error(
                note.path,
                fence.line,
                FENCE_RULE,
                "this code block doesn't name its language",
                "write the language after the opening fence, e.g. ```python (```text for plain text)",
            )
