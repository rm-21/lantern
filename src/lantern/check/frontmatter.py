"""Front matter rules: the block exists, its fields are right, and ids are unique within a project."""

import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import PurePosixPath

from lantern import space
from lantern.check.context import Context, Note
from lantern.check.findings import Finding, error

FRONT_MATTER_RULE = "front-matter"
ID_RULE = "id"


def _field_line(note: Note, field: str | None) -> int:
    if note.front is None:
        return 1
    if field is not None:
        for offset, line in enumerate(space.lines(note.front.text)):
            if re.match(rf"^{re.escape(field)}\s*:", line):
                return note.front.first_line + offset
    return note.front.first_line - 1


def check_note(note: Note) -> Iterator[Finding]:
    """Check one note's front matter.

    Args:
        note: The note.

    Yields:
        A finding per problem.
    """
    if note.front is None and not note.problems:
        yield error(
            note.path,
            1,
            FRONT_MATTER_RULE,
            "the note has no front matter",
            "start the file with a '---' block holding id, title and summary (see `lantern guide`)",
        )
        return
    for problem in note.problems:
        rule = ID_RULE if problem.field == "id" else FRONT_MATTER_RULE
        yield error(note.path, _field_line(note, problem.field), rule, problem.message, problem.fix)


def check_project(project: str, scope: frozenset[PurePosixPath], context: Context) -> Iterator[Finding]:
    """Check that no two notes of a project share an id.

    Args:
        project: The project's name.
        scope: The paths being checked; only duplicates involving one of them are reported.
        context: The tree.

    Yields:
        A finding for each note in scope whose id another note also uses.
    """
    by_id: dict[str, list[Note]] = defaultdict(list)
    for path in context.project_paths(project):
        note = context.note(path)
        if note is not None and note.meta is not None:
            by_id[note.meta.id].append(note)
    for note_id, notes in by_id.items():
        if len(notes) < 2:
            continue
        for note in notes:
            if note.path in scope:
                others = ", ".join(str(other.path) for other in notes if other is not note)
                yield error(
                    note.path,
                    _field_line(note, "id"),
                    ID_RULE,
                    f"id {note_id} is also used by {others}",
                    f"give the newer note a fresh id, e.g. {space.new_id()}; keep the old id on the note "
                    "its threads belong to",
                )
